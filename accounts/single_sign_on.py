"""Single sign-on for staff through the laboratory's OpenID Connect provider.

Off unless the deployment sets OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET
(config/settings.py): until then no page offers it and its addresses answer as not found.

Protocol. This application is a confidential client of one provider (OIDC_ISSUER). A sign-in or a
link uses the authorization code flow with PKCE (RFC 7636, S256), a `state` bound to the browser's
session and a `nonce` bound to the ID token; each request is answered once and within
PENDING_SECONDS. The ID token is taken from the token endpoint and must be signed with an
asymmetric algorithm by a key the provider publishes, name this provider as issuer and this
client as its only audience, carry the nonce, a subject and current times (OpenID Connect Core 1.0
section 3.1.3.7). Authlib does the protocol work; this module gives it only a checked copy of the
provider's discovery document (the issuer must be OIDC_ISSUER, every endpoint https on the
issuer's host or a host the deployment lists in OIDC_ENDPOINT_HOSTS), and every request to the
provider goes through ProviderSession: only to those hosts, with OIDC_TIMEOUT_SECONDS, never
following a redirect. Discovery is read once a process (again after DISCOVERY_SECONDS), and the
keys again when a token names a key the provider did not publish before.

Identity. The provider names a person by issuer and subject (`iss` plus `sub`, the only claims the
specification keeps stable): those two are the link, never an email address or a name. The label
kept with a link (a user name, a verified email address or a name the provider gave when the link
was made) is only for people to recognize it.

Linking is the owner's act. A signed-in staff account confirms it is them (accounts.confirmation:
the password and the account's second factor, as for other security changes), then signs in at the
provider (always with prompt=login) and comes back to the same session, which must still be the
session that confirmed. No one else can link an account: not an administrator, not the provider by
matching an address. Client portal accounts, the scheduled jobs' account and shared demonstration
accounts cannot link. One open link for each account and for each identity (the database's unique
indexes decide between two at once). Unlinking is the owner's act (after confirming it is them) or
a superuser's in the admin console (with a reason, after confirming it is them). An ended link is
kept, with when it ended; the database refuses to delete a link or change who and what it links
(accounts migration 0010). Unlinking stops later sign-ins through the link; sessions already open
stay open until they end (the admin console's End sessions signs them out).

Signing in. The provider's identity must be linked to an active staff account: anything else is
refused with one message (NOT_SIGNED_IN) that says nothing about which accounts exist. The provider
never creates an account and never grants, changes or removes a role or a capability: it only
names which linked account signs in. A sign-in that passes enters allauth's own sign-in
(accounts.single_sign_on_views), as a password does: a deactivated account and the scheduled
jobs' account are refused there too (accounts.adapter), the account's own second factor is asked
for after it unless the deployment says the provider asks for one (OIDC_SECOND_FACTOR_AT_PROVIDER),
and the session it starts follows every session rule (accounts.sessions: limits, the session list,
sign-in history with what it proved, accounts.enrolment's hold where the laboratory's rule covers
the account, accounts.compromised's Choose a new password). When the session starts, the link is
read again under its lock (signing_in, from accounts.sessions.start_session): a link ended, or an
account no longer staff, since the provider answered starts the session ended.

Audit. Linking, unlinking, a sign-in through single sign-on and a refused one are audit events on
the account (core.audit), with the link's id and the issuer: never a token, a code, the subject,
the label or any other claim of the person's at the provider. A refusal for an identity linked to
no account names no account: it is written only to the sign-in log (pathology_lims.signin). The
client secret is never shown, logged or audited.

Lock order. Linking and unlinking by the owner hold the acting account first (accounts.acting.
hold_actor: its access gate shared, its row and its role rows FOR KEY SHARE, its session row FOR
SHARE), then the link row (FOR NO KEY UPDATE) or the new link's index entries. A superuser's
unlink holds the superuser's account (hold_actor), then the link row. A sign-in's session start
takes its own locks first (accounts.sessions.start_session: the session-ending lock, the access
gate shared, earlier session rows, the account row FOR NO KEY UPDATE), then the link row FOR NO
KEY UPDATE. The account row's locks above are compatible with each other, and each path takes the
link row last, so none waits for another in a cycle.
"""

import logging
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from .models import AccountSession, SignInEvent, SignInFactor, SingleSignOnLink
from .single_sign_on_settings import loopback_http, secure_url

logger = logging.getLogger("pathology_lims.signin")

# Seconds between leaving for the provider and coming back with its answer.
PENDING_SECONDS = 600
# Seconds of clock difference allowed between the provider and this server.
LEEWAY_SECONDS = 60
# The checked discovery document is used this long, then read again.
DISCOVERY_SECONDS = 24 * 60 * 60
# After the provider could not be used (discovery, the keys or the token: no answer in time, no
# connection, a redirect, a server error or an answer too large), sign-ins and links wait this long
# before the same server process asks it again.
RETRY_SECONDS = 30
# The largest answer read from the provider; a larger one counts as the provider being unavailable.
RESPONSE_BYTES = 1024 * 1024
# Asymmetric signature algorithms only: a symmetric one would make the client secret a signing key
# (anyone holding it could make a token). RS256 is the one every provider supports (OpenID Connect
# Core 1.0 section 15.1).
SIGNING_ALGORITHMS = (
    "RS256",
    "RS384",
    "RS512",
    "PS256",
    "PS384",
    "PS512",
    "ES256",
    "ES384",
    "ES512",
    "EdDSA",
)
# The browser session's key for the request under way at the provider (one at a time).
PENDING_KEY = "_single_sign_on"
# How allauth's record of a sign-in's steps names this one (accounts.signin_history).
METHOD = "sso"
SIGN_IN = "sign_in"
LINK = "link"
# What the label is taken from, in this order: an email address only when the provider says it is
# verified.
LABEL_CLAIMS = ("preferred_username", "email", "name")
LABEL_LIMIT = SingleSignOnLink._meta.get_field("label").max_length
SUBJECT_LIMIT = SingleSignOnLink._meta.get_field("subject").max_length
# The sign-in factors a session started through single sign-on records.
FACTORS = frozenset(
    {
        SignInFactor.SINGLE_SIGN_ON,
        SignInFactor.SINGLE_SIGN_ON_AUTHENTICATOR,
        SignInFactor.SINGLE_SIGN_ON_RECOVERY_CODE,
        SignInFactor.SINGLE_SIGN_ON_PROVIDER,
    }
)
# Audit actions (core.audit), all on the account (accounts.user).
LINKED = "account.single_sign_on_linked"
UNLINKED = "account.single_sign_on_unlinked"
SIGNED_IN = "account.single_sign_on_signed_in"
REFUSED_ACTION = "account.single_sign_on_refused"
ACTIONS = (LINKED, UNLINKED, SIGNED_IN, REFUSED_ACTION)

UNAVAILABLE = (
    "Single sign-on is not available right now. Try again later, or sign in with your password."
)
EXPIRED = (
    "That single sign-on was not started in this browser, was already used or took longer than "
    "10 minutes. Start again."
)
REFUSED = "The answer from {provider} was not accepted. Try again."
CANCELLED = "Signing in at {provider} was cancelled or not completed."
# The one answer to every identity that does not sign in (not linked, or linked to an account that
# is not an active staff account): it says nothing about which accounts exist.
NOT_SIGNED_IN = (
    "Single sign-on did not sign you in. Sign in with your password, and link your account under "
    "Single sign-on in the account menu, or ask your laboratory's administrator."
)
ALREADY_LINKED = "Your account is already linked. Unlink it first."
NOT_LINKED = "The account is not linked to single sign-on."
LINKED_ELSEWHERE = "That identity at {provider} is already linked to another account here."
NOT_YOURS = "Linking was started in another session or for another account. Start again."
STAFF_ONLY = "Single sign-on is for laboratory staff accounts."
SHARED = "This is a shared demonstration account. It cannot be linked to single sign-on."
CHANGED_MEANWHILE = "The link changed while this page was open. Look at it again and start again."
UNLINK_ENDED = "The link shown was already ended, so nothing was unlinked. " + NOT_LINKED
NO_LOCAL_FACTOR = (
    "Your account has no password or authenticator app to confirm it is you, so its single "
    "sign-on cannot be changed from here. Ask your laboratory's administrator to reset your "
    "password."
)
ISOLATION = "Single sign-on can be changed only at READ COMMITTED."


class ProviderUnavailable(Exception):  # noqa: N818 - named for what happened
    """The provider's discovery, keys or token endpoint could not be used. `step` is a fixed word
    for the sign-in log: discovery, keys, token, request or waiting (a back-off under way)."""

    def __init__(self, message="", step="provider"):
        super().__init__(message)
        self.step = step


class Refused(Exception):  # noqa: N818
    """The provider's answer was not accepted. `message` is safe to show; `reason` goes to the log
    (a fixed word, never anything the answer carried)."""

    def __init__(self, message, reason):
        super().__init__(message)
        self.message = message
        self.reason = reason


@dataclass(frozen=True)
class Identity:
    issuer: str
    subject: str
    label: str


def configured():
    """Whether the deployment configured single sign-on (all three settings)."""
    return bool(
        getattr(settings, "SINGLE_SIGN_ON", False)
        and settings.OIDC_ISSUER
        and settings.OIDC_CLIENT_ID
        and settings.OIDC_CLIENT_SECRET
    )


def provider_name():
    return settings.OIDC_PROVIDER_NAME


def _text(template):
    return template.format(provider=provider_name())


# --- Requests to the provider --------------------------------------------------------------------


def allowed_hosts():
    """The hosts the provider's endpoints may use: the issuer's and OIDC_ENDPOINT_HOSTS."""
    issuer = urlsplit(settings.OIDC_ISSUER).hostname
    return {host for host in (issuer, *settings.OIDC_ENDPOINT_HOSTS) if host}


def _loopback_allowed():
    """Plain http on this machine's loopback address: only with DEBUG on, and only for a provider
    whose issuer is itself such an address (accounts.single_sign_on_settings)."""
    return bool(settings.DEBUG) and loopback_http(settings.OIDC_ISSUER)


def endpoint_allowed(url):
    """Whether this application may send a request, or a browser, to `url` for the provider."""
    return (
        secure_url(url, loopback=_loopback_allowed()) and urlsplit(url).hostname in allowed_hosts()
    )


def _outage(step):
    """The provider could not be used: it is not asked again for RETRY_SECONDS."""
    _unavailable_until[_key()] = time.monotonic() + RETRY_SECONDS
    return ProviderUnavailable("The provider could not be used.", step=step)


def _read_body(response, deadline):
    """Accept an uncompressed body of at most RESPONSE_BYTES. Check the monotonic deadline
    before each read. If time remains and the socket is available, set its timeout to the
    remaining time, with a minimum of 0.01 seconds."""
    import requests
    from urllib3.exceptions import HTTPError, ReadTimeoutError

    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if encoding not in ("", "identity"):
        raise requests.ConnectionError("The provider sent a compressed answer.")
    declared = response.headers.get("Content-Length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > RESPONSE_BYTES:
        raise requests.ConnectionError("The provider's answer is too large.")
    raw = response.raw
    chunks, size = [], 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise requests.Timeout("The provider's answer took too long.")
        connection_ = getattr(raw, "connection", None) or getattr(raw, "_connection", None)
        sock = getattr(connection_, "sock", None)
        if sock is not None:
            sock.settimeout(max(remaining, 0.01))
        try:
            reader = getattr(raw, "read1", None) or raw.read
            chunk = reader(64 * 1024, decode_content=False)
        except (ReadTimeoutError, TimeoutError) as exc:
            raise requests.Timeout("The provider's answer took too long.") from exc
        except (HTTPError, OSError) as exc:
            raise requests.ConnectionError("The provider's answer was cut off.") from exc
        if not chunk:
            break
        size += len(chunk)
        if size > RESPONSE_BYTES:
            raise requests.ConnectionError("The provider's answer is too large.")
        chunks.append(chunk)
    return b"".join(chunks)


def _bounded(session):
    """Return the session with timeouts for provider connections and reads. The system resolver
    has its own time limit. Each address tried gets OIDC_TIMEOUT_SECONDS to connect. The TLS
    handshake, each wait for headers and each body read get at most OIDC_TIMEOUT_SECONDS.
    Headers and body reads can time out sooner. There is no single time limit for a whole
    request. _read_body enforces the size limit."""
    from requests.adapters import HTTPAdapter
    from urllib3.util import Timeout

    class BoundedAdapter(HTTPAdapter):
        def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
            budget = settings.OIDC_TIMEOUT_SECONDS
            deadline = time.monotonic() + budget
            response = super().send(
                request,
                stream=True,
                timeout=Timeout(connect=budget, read=budget, total=budget),
                verify=verify,
                cert=cert,
                proxies=proxies,
            )
            try:
                response._content = _read_body(response, deadline)
            finally:
                response.close()
            return response

    adapter = BoundedAdapter()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers["Accept-Encoding"] = "identity"
    return session


def _session_class():
    import requests
    from authlib.integrations.requests_client import OAuth2Session

    class ProviderSession(OAuth2Session):
        """Every request to the provider's keys and token endpoint: only to an allowed host, never
        following a redirect, with the connection, read and size limits set by _bounded.
        No answer in time, no connection, a redirect, a server error or an answer too large is
        an outage (_outage)."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            _bounded(self)

        def request(self, method, url, withhold_token=False, auth=None, **kwargs):
            step = "token" if method.upper() == "POST" else "keys"
            if not endpoint_allowed(url):
                raise ProviderUnavailable("Not one of the provider's addresses.", step=step)
            kwargs["allow_redirects"] = False
            kwargs["timeout"] = settings.OIDC_TIMEOUT_SECONDS
            try:
                response = super().request(
                    method, url, withhold_token=withhold_token, auth=auth, **kwargs
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                raise _outage(step) from exc
            if 300 <= response.status_code < 400 or response.status_code >= 500:
                raise _outage(step)
            return response

    return ProviderSession


def _without_exchange_details(record):
    return record.levelno > logging.DEBUG


def quiet_library_logging():
    """Authlib writes the PKCE verifier to its log at DEBUG level when it makes a request: its
    exchange logging is switched off, whatever level the deployment's logging asks for (called
    from accounts.apps). The filter sits on the logger that writes it, so a level set later on
    another logger cannot let the line through."""
    for name in ("authlib.integrations.base_client.sync_app", "authlib"):
        library = logging.getLogger(name)
        if _without_exchange_details not in library.filters:
            library.addFilter(_without_exchange_details)
    logging.getLogger("authlib").setLevel(logging.INFO)


# The discovery keys the client uses. Everything else in the document is dropped, so that a key
# such as scope, code_challenge_method or token_endpoint_auth_method cannot override the client's
# own settings (Authlib passes the document to its session).
METADATA_KEYS = (
    "issuer",
    "authorization_endpoint",
    "token_endpoint",
    "jwks_uri",
    "id_token_signing_alg_values_supported",
    "authorization_response_iss_parameter_supported",
)
ENDPOINTS = ("authorization_endpoint", "token_endpoint", "jwks_uri")

_clients = {}
_unavailable_until = {}
_lock = threading.Lock()


def checked_metadata(document):
    """The document's keys the client uses, checked; None when it does not describe OIDC_ISSUER
    with endpoints this application may use (OpenID Connect Discovery 1.0 sections 3 and 4.3)."""
    if not isinstance(document, dict):
        return None
    kept = {key: document[key] for key in METADATA_KEYS if key in document}
    if kept.get("issuer") != settings.OIDC_ISSUER:
        return None
    if not all(endpoint_allowed(kept.get(key)) for key in ENDPOINTS):
        return None
    offered = kept.get("id_token_signing_alg_values_supported")
    offered = offered if isinstance(offered, list) else ["RS256"]
    kept["id_token_signing_alg_values_supported"] = [
        alg for alg in SIGNING_ALGORITHMS if alg in offered
    ] or ["RS256"]
    kept["authorization_response_iss_parameter_supported"] = (
        kept.get("authorization_response_iss_parameter_supported") is True
    )
    return kept


def _key():
    return (
        settings.OIDC_ISSUER,
        settings.OIDC_CLIENT_ID,
        settings.OIDC_CLIENT_SECRET,
        tuple(settings.OIDC_SCOPES),
        settings.OIDC_TOKEN_AUTH_METHOD,
        tuple(settings.OIDC_ENDPOINT_HOSTS),
    )


@sensitive_variables()
def client():
    """The provider's client with its checked discovery document; raises ProviderUnavailable,
    also for RETRY_SECONDS after the provider could not be used (_outage)."""
    import requests
    from authlib.integrations.django_client import DjangoIntegration, DjangoOAuth2App

    if not configured():
        raise ProviderUnavailable("Single sign-on is not configured.", step="configuration")
    key = _key()
    if _unavailable_until.get(key, 0) > time.monotonic():
        raise ProviderUnavailable("The provider was unavailable a moment ago.", step="waiting")
    found = _clients.get(key)
    if found is not None and time.monotonic() - found.checked_at < DISCOVERY_SECONDS:
        return found
    with _lock:
        if _unavailable_until.get(key, 0) > time.monotonic():
            raise ProviderUnavailable("The provider was unavailable a moment ago.", step="waiting")
        found = _clients.get(key)
        if found is not None and time.monotonic() - found.checked_at < DISCOVERY_SECONDS:
            return found
        url = settings.OIDC_ISSUER.rstrip("/") + "/.well-known/openid-configuration"
        try:
            if not endpoint_allowed(url):
                raise ProviderUnavailable("The issuer is not an address this application uses.")
            with _bounded(requests.Session()) as session:
                response = session.get(
                    url,
                    headers={"Accept": "application/json"},
                    timeout=settings.OIDC_TIMEOUT_SECONDS,
                    allow_redirects=False,
                )
            if response.status_code != 200:
                raise ProviderUnavailable("The discovery document was not returned.")
            kept = checked_metadata(response.json())
            if kept is None:
                raise ProviderUnavailable("The discovery document does not describe OIDC_ISSUER.")
        except Exception as exc:
            raise _outage("discovery") from exc

        class App(DjangoOAuth2App):
            client_cls = _session_class()

        app = App(
            DjangoIntegration("single_sign_on"),
            "single_sign_on",
            client_id=settings.OIDC_CLIENT_ID,
            client_secret=settings.OIDC_CLIENT_SECRET,
            client_kwargs={
                "scope": " ".join(settings.OIDC_SCOPES),
                "code_challenge_method": "S256",
                "token_endpoint_auth_method": settings.OIDC_TOKEN_AUTH_METHOD,
            },
            # No discovery address: the document above, checked, is the only metadata.
            **kept,
        )
        app.checked_at = time.monotonic()
        _clients.clear()
        _clients[key] = app
        _unavailable_until.pop(key, None)
    return app


def reset():
    """Forget the provider's discovery document and keys (tests, and a changed configuration)."""
    with _lock:
        _clients.clear()
        _unavailable_until.clear()


# --- The code flow -------------------------------------------------------------------------------


def begin(purpose, redirect_uri, **context):
    """Start a sign-in or a link at the provider: (the provider's address for the browser, what
    the browser's session keeps until the answer). Raises ProviderUnavailable."""
    app = client()
    # Linking always asks the provider to authenticate the person anew: a session someone else
    # left open at the provider in this browser must not be the identity linked.
    prompt = "login" if purpose == LINK else settings.OIDC_PROMPT
    extra = {"prompt": prompt} if prompt else {}
    created = app.create_authorization_url(
        redirect_uri,
        state=secrets.token_urlsafe(32),
        nonce=secrets.token_urlsafe(32),
        **extra,
    )
    url = created.get("url")
    if (
        not isinstance(url, str)
        or not endpoint_allowed(url)
        or "code_challenge_method=S256" not in url
        or "response_type=code" not in url
        or not created.get("code_verifier")
    ):
        raise ProviderUnavailable(
            "The request would not use the code flow with PKCE.", step="request"
        )
    pending = {
        "purpose": purpose,
        "state": created["state"],
        "nonce": created["nonce"],
        "code_verifier": created["code_verifier"],
        "redirect_uri": redirect_uri,
        "prompt": prompt,
        "started": timezone.now().timestamp(),
        **context,
    }
    return url, pending


def answered(pending, params):
    """Whether the provider's answer `params` is for the pending request `pending` (its state) and
    came back in time."""
    if not isinstance(pending, dict):
        return False
    state = params.get("state")
    expected = pending.get("state")
    try:
        started = float(pending["started"])
    except KeyError, TypeError, ValueError:
        return False
    return (
        isinstance(state, str)
        and isinstance(expected, str)
        and bool(expected)
        and constant_time_compare(state, expected)
        and pending.get("purpose") in (SIGN_IN, LINK)
        and 0 <= timezone.now().timestamp() - started <= PENDING_SECONDS
    )


CLAIMED = "claimed"
TAKEN = "taken"
CLAIM_UNAVAILABLE = "unavailable"


def claim(pending):
    """Whether this request claimed the answer to `pending` (claim_outcome is CLAIMED)."""
    return claim_outcome(pending) == CLAIMED


def claim_outcome(pending):
    """Claim the answer to `pending` (answered()) once, across every request and server process:
    CLAIMED for the first request that claims it; TAKEN when another request did, even one that read
    the same browser session before the first wrote it; CLAIM_UNAVAILABLE when the shared cache
    could not be read or written (then nobody holds the claim, and the answer is refused like any
    other). Kept in the shared cache (a row with a unique key, a keyed digest of the state) for as
    long as the request could still be answered."""
    from django.core.cache import cache
    from django.db import DatabaseError

    key = f"single_sign_on:answered:{pending['state']}"
    try:
        with transaction.atomic():
            if cache.add(key, True, timeout=PENDING_SECONDS + LEEWAY_SECONDS):
                return CLAIMED
        # Django's database cache reports a failed write as it reports a key held: read it back.
        with transaction.atomic():
            return TAKEN if cache.get(key) is not None else CLAIM_UNAVAILABLE
    except DatabaseError:
        return CLAIM_UNAVAILABLE


def discard_sign_in(request):
    """Forget every sign-in under way in this browser (for a browser not signed in): the request at
    the provider, allauth's sign-in waiting at a later step (the authenticator, say) and the steps
    it recorded, so that a refused answer leaves nothing to resume."""
    from allauth.account.internal.flows.login import clear_authentication_records
    from allauth.account.internal.stagekit import clear_login

    request.session.pop(PENDING_KEY, None)
    clear_login(request)
    clear_authentication_records(request)


def _only_this_client(claims, value):
    return value == settings.OIDC_CLIENT_ID or value == [settings.OIDC_CLIENT_ID]


@sensitive_variables()
def identity(pending, params):
    """Exchange the provider's code for an ID token and check it; returns the Identity. Raises
    Refused (with a message to show) or ProviderUnavailable. `pending` must be answered()."""
    app = client()
    # RFC 9207 section 2.4: an iss parameter in the answer names this provider, and a provider
    # that says it sends one must send it.
    issuer = params.get("iss")
    if issuer is None and app.server_metadata.get("authorization_response_iss_parameter_supported"):
        raise Refused(_text(REFUSED), "issuer_missing")
    if issuer is not None and issuer != settings.OIDC_ISSUER:
        raise Refused(_text(REFUSED), "issuer")
    if params.get("error") is not None:
        error = params.get("error")
        if error in ("access_denied", "login_required", "interaction_required"):
            raise Refused(_text(CANCELLED), "cancelled")
        raise Refused(_text(REFUSED), "error")
    code = params.get("code")
    if not isinstance(code, str) or not code or len(code) > 4096:
        raise Refused(_text(REFUSED), "code")
    try:
        token = app.fetch_access_token(
            redirect_uri=pending["redirect_uri"],
            code=code,
            code_verifier=pending["code_verifier"],
        )
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise Refused(_text(REFUSED), "token") from exc
    if not isinstance(token, dict) or not isinstance(token.get("id_token"), str):
        raise Refused(_text(REFUSED), "no_id_token")
    try:
        claims = app.parse_id_token(
            token,
            nonce=pending["nonce"],
            claims_options={
                "iss": {"essential": True, "value": settings.OIDC_ISSUER},
                # This client alone: a token that also names other audiences is refused (OpenID
                # Connect Core 1.0 section 3.1.3.7, step 3).
                "aud": {
                    "essential": True,
                    "value": settings.OIDC_CLIENT_ID,
                    "validate": _only_this_client,
                },
                "sub": {"essential": True},
                "exp": {"essential": True},
                "iat": {"essential": True},
                "nonce": {"essential": True},
            },
            leeway=LEEWAY_SECONDS,
        )
    except ProviderUnavailable:
        raise
    except Exception as exc:
        raise Refused(_text(REFUSED), "id_token") from exc
    if not claims or not constant_time_compare(str(claims.get("nonce", "")), pending["nonce"]):
        raise Refused(_text(REFUSED), "nonce")
    # With prompt=login the provider was asked to authenticate the person anew: when the token
    # says when that happened, it must be after this request started.
    stated = claims.get("auth_time")
    if (
        "login" in str(pending.get("prompt", "")).split()
        and isinstance(stated, (int, float))
        and not isinstance(stated, bool)
        and stated < float(pending["started"]) - LEEWAY_SECONDS
    ):
        raise Refused(_text(REFUSED), "auth_time")
    subject = claims.get("sub")
    if not valid_subject(subject):
        raise Refused(_text(REFUSED), "subject")
    return Identity(settings.OIDC_ISSUER, subject, _label(claims, subject))


def valid_subject(subject):
    """A subject as OpenID Connect Core 1.0 section 2 defines it: 1 to 255 ASCII characters (the
    database holds the same limit, migration 0010), not blank and without control characters
    (PostgreSQL cannot store a NUL)."""
    return (
        isinstance(subject, str)
        and 1 <= len(subject) <= SUBJECT_LIMIT
        and subject.isascii()
        and subject.isprintable()
        and bool(subject.strip())
    )


def _label(claims, subject):
    shown = [c for c in LABEL_CLAIMS if c != "email" or claims.get("email_verified") is True]
    for name in shown:
        value = claims.get(name)
        if isinstance(value, str):
            value = "".join(ch for ch in value if ch.isprintable()).strip()
            if value:
                return value[:LABEL_LIMIT]
    return subject[:LABEL_LIMIT]


# --- Links ---------------------------------------------------------------------------------------


def current_link(user):
    """The account's open link, or None."""
    return SingleSignOnLink.objects.filter(user_id=user.pk, unlinked_at__isnull=True).first()


def ended_links(user):
    """The account's ended links, newest first."""
    return list(
        SingleSignOnLink.objects.filter(user_id=user.pk, unlinked_at__isnull=False).order_by(
            "-unlinked_at", "-id"
        )
    )


def signs_in(link):
    """Whether an open link signs in now: made with the provider configured now."""
    return link is not None and link.unlinked_at is None and link.issuer == settings.OIDC_ISSUER


def link_refusal(user):
    """Why `user`, as read now, may not use single sign-on, as a message, or None. The one rule for
    making a link (start_link, link), for the account the provider's answer names (account_for) and
    for the session that answer starts (signing_in): an active staff account (not a client portal
    account), not the scheduled jobs' account, not a shared demonstration account."""
    from jobs.actor import is_system_account

    if not user.is_active or user.client_id is not None or is_system_account(user):
        return STAFF_ONLY
    if user.credentials_locked:
        return SHARED
    return None


def is_staff_account(user):
    """Whether `user`, as read now, may use single sign-on (link_refusal finds nothing)."""
    return link_refusal(user) is None


def _writable():
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('transaction_isolation')")
        isolation = cursor.fetchone()[0]
    from core.preferences import WRITABLE_ISOLATION

    if isolation not in WRITABLE_ISOLATION:
        raise ValidationError(ISOLATION)


def _held(actor):
    """The acting account held for this change (accounts.acting.hold_actor), as read under it."""
    from .acting import hold_actor

    held = hold_actor(actor)
    if held is None:
        raise PermissionDenied("Your account is no longer available.")
    return held


def _audit(*, actor, account, action, before, after, reason=""):
    from core.audit import record_event

    record_event(actor=actor, action=action, obj=account, before=before, after=after, reason=reason)


def _link_state(link):
    """What an audit event says of a link: its id, the issuer and when it was made and ended
    (never the subject or the label, which are the person's claims at the provider)."""
    if link is None:
        return {"single_sign_on": "not linked"}
    return {
        "single_sign_on": "linked" if link.unlinked_at is None else "unlinked",
        "link": link.pk,
        "issuer": link.issuer,
        "linked_at": link.linked_at.isoformat() if link.linked_at else None,
        **({"unlinked_at": link.unlinked_at.isoformat()} if link.unlinked_at else {}),
    }


def start_link(*, actor, session_id):
    """What the browser's session keeps about the owner for a link about to start (after the
    owner confirmed it is them): their account and the session. Raises PermissionDenied for an
    account that cannot link and ValidationError for one already linked (before the provider is
    asked, so nothing is spent)."""
    refused = link_refusal(actor)
    if refused:
        raise PermissionDenied(refused)
    if current_link(actor) is not None:
        raise ValidationError(ALREADY_LINKED)
    if session_id is None:
        raise PermissionDenied(NOT_YOURS)
    return {"user": actor.pk, "session": str(session_id)}


def link(*, actor, pending, found, session_id):
    """Link the owner's account to the identity the provider returned; returns the link.

    `pending` is the request the owner started after confirming it is them, in this session;
    `session_id` is the session this request is signed in through."""
    if not isinstance(found, Identity):
        raise TypeError("found must be the Identity the provider's answer gave.")
    if (
        not isinstance(pending, dict)
        or pending.get("purpose") != LINK
        or pending.get("user") != actor.pk
        or session_id is None
        or pending.get("session") != str(session_id)
    ):
        raise PermissionDenied(NOT_YOURS)
    if found.issuer != settings.OIDC_ISSUER:
        raise ValidationError(_text(REFUSED))
    with transaction.atomic():
        _writable()
        user = _held(actor)
        refused = link_refusal(user)
        if refused:
            raise PermissionDenied(refused)
        try:
            with transaction.atomic():
                created = SingleSignOnLink.objects.create(
                    user=user, issuer=found.issuer, subject=found.subject, label=found.label
                )
        except IntegrityError as exc:
            # One of the unique indexes: the account has an open link, or the identity has one.
            if current_link(user) is not None:
                raise ValidationError(ALREADY_LINKED) from exc
            raise ValidationError(_text(LINKED_ELSEWHERE)) from exc
        created.refresh_from_db(fields=["linked_at"])
        _audit(
            actor=user,
            account=user,
            action=LINKED,
            before=_link_state(None),
            after=_link_state(created),
            reason="Linked by the account's owner.",
        )
    return created


def unlink_own(*, actor, drawn):
    """The owner ends their own link (after confirming it is them). `drawn` is the id of the link
    the page showed: a link changed since is refused. Returns the ended link."""
    with transaction.atomic():
        _writable()
        user = _held(actor)
        if user.credentials_locked:
            raise PermissionDenied(SHARED)
        return _end_link(actor=user, account=user, drawn=drawn, reason="Unlinked by the owner.")


def unlink_by_administrator(*, actor, account_id, drawn, reason):
    """A superuser who owns the account administration ends another account's link (or their own),
    with a reason. Returns the ended link."""
    from .session_list import can_end_sessions

    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError("Give a reason.")
    if isinstance(account_id, bool) or not isinstance(account_id, int):
        raise ValueError("account_id must be an account's id.")
    with transaction.atomic():
        _writable()
        held = _held(actor)
        if not can_end_sessions(held):
            raise PermissionDenied("Only a superuser who manages accounts can unlink an account.")
        from .models import User

        account = User.objects.filter(pk=account_id).first()
        if account is None:
            raise User.DoesNotExist
        return _end_link(actor=held, account=account, drawn=drawn, reason=reason.strip())


def _link_id(value):
    """The id of the link a page showed, as a real integer (never a flag, text or anything else)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(CHANGED_MEANWHILE)
    return value


def _end_link(*, actor, account, drawn, reason):
    drawn = _link_id(drawn)
    found = (
        SingleSignOnLink.objects.select_for_update(no_key=True)
        .filter(user_id=account.pk, unlinked_at__isnull=True)
        .first()
    )
    if found is None:
        raise ValidationError(NOT_LINKED)
    if found.pk != drawn:
        raise ValidationError(CHANGED_MEANWHILE)
    before = _link_state(found)
    SingleSignOnLink.objects.filter(pk=found.pk).update(unlinked_at=Now())
    found.refresh_from_db(fields=["unlinked_at"])
    _audit(
        actor=actor,
        account=account,
        action=UNLINKED,
        before=before,
        after=_link_state(found),
        reason=reason,
    )
    return found


# --- Signing in ----------------------------------------------------------------------------------


def account_for(found, request):
    """The staff account linked to `found`, to sign in through allauth's sign-in; or None, with
    the refusal recorded (the sign-in history and the audit history of a linked account, and the
    sign-in log). Decided again under the link's lock when the session starts (signing_in)."""
    from .models import User
    from .signin_history import record

    owner = (
        SingleSignOnLink.objects.filter(
            issuer=found.issuer, subject=found.subject, unlinked_at__isnull=True
        )
        .values_list("pk", "user_id")
        .first()
    )
    if owner is None or found.issuer != settings.OIDC_ISSUER:
        log_refusal(None, request, "not_linked")
        return None, None
    link_id, user_id = owner
    user = User.objects.filter(pk=user_id).first()
    if user is None:
        log_refusal(None, request, "not_linked")
        return None, None
    if not is_staff_account(user):
        ending = (
            AccountSession.Ending.DEACTIVATED
            if not user.is_active
            else AccountSession.Ending.SINGLE_SIGN_ON_REFUSED
        )
        with transaction.atomic():
            record(
                user,
                SignInEvent.Kind.REFUSED,
                request,
                factor=SignInFactor.SINGLE_SIGN_ON,
                ending=ending,
            )
            _audit(
                actor=user,
                account=user,
                action=REFUSED_ACTION,
                before={},
                after={"link": link_id, "issuer": found.issuer, "refused": ending},
            )
        log_refusal(user, request, ending)
        return None, None
    return user, link_id


def signing_in(user, link_id):
    """For a session starting through single sign-on (accounts.sessions.start_session, after the
    account's row is locked): whether link `link_id` still links this account, now a staff
    account, to the configured provider, read under the link's lock; if so, its last use is moved
    to now. Returns the link's id, or None when the sign-in is refused."""
    if link_id is None:
        return None
    found = (
        SingleSignOnLink.objects.select_for_update(no_key=True)
        .filter(pk=link_id, user_id=user.pk, unlinked_at__isnull=True)
        .first()
    )
    if found is None or not signs_in(found):
        return None
    current = type(user).objects.filter(pk=user.pk).first()
    if current is None or not is_staff_account(current):
        return None
    SingleSignOnLink.objects.filter(pk=found.pk).update(last_used_at=Now())
    return found.pk


def session_started(user, *, link_id, session_id, factor, refused):
    """The audit event of a session that a sign-in through single sign-on started (in its
    transaction, accounts.sessions.start_session): signed in, or refused with `refused`."""
    after = {
        "link": link_id,
        "issuer": settings.OIDC_ISSUER,
        "factor": factor,
        "session": str(session_id) if session_id else None,
    }
    if refused:
        after["refused"] = refused
    _audit(
        actor=user,
        account=user,
        action=REFUSED_ACTION if refused else SIGNED_IN,
        before={},
        after=after,
    )


def log_unavailable(request, step):
    """The provider could not be used for a request under way, in the sign-in log."""
    logger.warning("signin.sso_unavailable step=%s", step, extra={"request": request})


def log_refusal(user, request, reason):
    """A sign-in through single sign-on that did not sign in, in the sign-in log: with the
    username when it concerns a known account, and a fixed word for why."""
    from .signin_log import log_event

    log_event("signin.sso_refused", user, request, reason=reason)
