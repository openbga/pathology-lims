"""A local OpenID Connect provider for tests: discovery, authorization, token and key set.

It runs an HTTPS server on 127.0.0.1 in a thread of the test process, with its own signing key and
its own certificate authority and server certificate made when it starts (`ca_file`, which the
tests' fixture gives Requests as REQUESTS_CA_BUNDLE), so no test reaches the network and the
application checks the provider exactly as in a deployment: https only. The authorization
endpoint answers at once for the subject the test chose (next_subject), or with the error it
chose; with `interactive` it first shows a page with a Continue button (the browser journeys). So a
test drives the whole code flow with PKCE: the application fetches discovery, exchanges the code at
the token endpoint and checks the ID token against the key set. Attributes let a test make the
provider misbehave (claims, the signing key, a missing ID token, redirects, another issuer).
Synthetic only.
"""

import base64
import datetime
import hashlib
import html
import ipaddress
import json
import secrets
import shutil
import ssl
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from joserfc import jwt
from joserfc.jwk import KeySet, OctKey, RSAKey

CLIENT_ID = "example-test-client"
# Synthetic, listed in .gitleaks.toml.
CLIENT_SECRET = "synthetic-client-secret-for-tests"


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _pem(key):
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _certificates(directory):
    """A certificate authority made for this provider alone and a server certificate it signed
    for 127.0.0.1 and localhost, valid for a day: (CA file, server certificate file, key file)."""
    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic test provider CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    server = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    files = (directory / "ca.pem", directory / "server.pem", directory / "server.key")
    files[0].write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    files[1].write_bytes(server.public_bytes(serialization.Encoding.PEM))
    files[2].write_bytes(_pem(key))
    return files


class Provider:
    def __init__(self, *, host="127.0.0.1"):
        self.key = RSAKey.generate_key(2048, parameters={"kid": "key-1"})
        self.published = [self.key]
        self.next_subject = None
        self.claims = {}  # Extra claims of the next ID tokens, by subject.
        self.override = {}  # Claims replaced in every ID token (tampering tests); None drops one.
        self.sign_with = None  # Another key to sign with (not published).
        self.unsigned = False
        self.symmetric = False
        self.tamper = False  # Change the payload after signing.
        self.omit_id_token = False
        self.token_error = None
        self.error = None
        self.answer_iss = None  # RFC 9207 iss parameter in the authorization response.
        self.metadata_override = {}
        self.redirect_discovery = None  # Answer discovery with a redirect to this address.
        self.redirect_keys = None  # Answer the key set with a redirect to this address.
        self.interactive = False
        self.reuse_codes = False  # Accept a code again (tests that must not rest on its refusal).
        self.authorize_requests = []
        self.discovery_requests = 0
        self.key_requests = 0
        self.token_requests = []
        self.codes = {}
        self.directory = Path(tempfile.mkdtemp(prefix="oidc-provider-"))
        ca_file, certificate, key = _certificates(self.directory)
        self.ca_file = str(ca_file)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        self.server = ThreadingHTTPServer((host, 0), self._handler())
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.issuer = f"https://127.0.0.1:{self.server.server_address[1]}/realm"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.directory, ignore_errors=True)

    def rotate(self):
        """Publish only a new key and sign with it from now on."""
        self.key = RSAKey.generate_key(2048, parameters={"kid": f"key-{secrets.token_hex(4)}"})
        self.published = [self.key]

    def metadata(self):
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/token",
            "jwks_uri": f"{self.issuer}/jwks",
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "token_endpoint_auth_methods_supported": ["client_secret_basic"],
            "code_challenge_methods_supported": ["S256"],
            **self.metadata_override,
        }

    def id_token(self, subject, nonce):
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "sub": subject,
            "aud": CLIENT_ID,
            "exp": now + 300,
            "iat": now,
            "nonce": nonce,
            **self.claims.get(subject, {}),
            **self.override,
        }
        claims = {k: v for k, v in claims.items() if v is not None}
        if self.unsigned:
            header = _b64(json.dumps({"alg": "none"}).encode())
            return f"{header}.{_b64(json.dumps(claims).encode())}."
        if self.symmetric:
            key = OctKey.import_key(CLIENT_SECRET.encode())
            return jwt.encode({"alg": "HS256"}, claims, key)
        key = self.sign_with or self.key
        token = jwt.encode({"alg": "RS256", "kid": key.kid}, claims, key)
        if self.tamper:
            header, _payload, signature = token.split(".")
            changed = {**claims, "sub": f"{subject}-changed"}
            token = ".".join((header, _b64(json.dumps(changed).encode()), signature))
        return token

    def _answer(self, params):
        answer = {"state": params.get("state", "")}
        if self.error:
            answer["error"] = self.error
        else:
            code = secrets.token_urlsafe(16)
            self.codes[code] = {
                "subject": self.next_subject,
                "nonce": params.get("nonce"),
                "challenge": params.get("code_challenge"),
                "redirect_uri": params.get("redirect_uri"),
                "client_id": params.get("client_id"),
            }
            answer["code"] = code
        if self.answer_iss:
            answer["iss"] = self.answer_iss
        return f"{params['redirect_uri']}?{urlencode(answer)}"

    def _handler(self):
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _redirect(self, location):
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                url = urlsplit(self.path)
                path = url.path.removeprefix("/realm")
                params = {k: v[0] for k, v in parse_qs(url.query).items()}
                if path == "/.well-known/openid-configuration":
                    provider.discovery_requests += 1
                    if provider.redirect_discovery:
                        return self._redirect(provider.redirect_discovery)
                    return self._json(200, provider.metadata())
                if path == "/jwks":
                    provider.key_requests += 1
                    if provider.redirect_keys:
                        return self._redirect(provider.redirect_keys)
                    keys = KeySet(provider.published).as_dict(private=False)
                    return self._json(200, keys)
                if path == "/authorize":
                    provider.authorize_requests.append(params)
                    if provider.interactive and "continue" not in params:
                        query = html.escape(url.query, quote=True)
                        page = (
                            "<!doctype html><title>Example identity provider</title>"
                            "<h1>Example identity provider</h1>"
                            f"<p>Signed in as {html.escape(str(provider.next_subject))}.</p>"
                            f'<a href="?{query}&amp;continue=1">Continue</a>'
                        ).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(page)))
                        self.end_headers()
                        self.wfile.write(page)
                        return None
                    return self._redirect(provider._answer(params))
                return self._json(404, {"error": "not_found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
                provider.token_requests.append(form)
                expected = (
                    "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
                )
                if self.headers.get("Authorization") != expected:
                    return self._json(401, {"error": "invalid_client"})
                if provider.token_error:
                    return self._json(400, {"error": provider.token_error})
                if provider.reuse_codes:
                    grant = provider.codes.get(form.get("code"))
                else:
                    grant = provider.codes.pop(form.get("code"), None)
                verifier = form.get("code_verifier", "")
                if (
                    grant is None
                    or form.get("grant_type") != "authorization_code"
                    or form.get("redirect_uri") != grant["redirect_uri"]
                    or _b64(hashlib.sha256(verifier.encode()).digest()) != grant["challenge"]
                ):
                    return self._json(400, {"error": "invalid_grant"})
                body = {"access_token": secrets.token_urlsafe(16), "token_type": "Bearer"}
                body["expires_in"] = 300
                if not provider.omit_id_token:
                    body["id_token"] = provider.id_token(grant["subject"], grant["nonce"])
                return self._json(200, body)

        return Handler
