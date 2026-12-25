"""The checks on single sign-on's deployment settings (config/settings.py), made when the settings
load, and the address rules the provider's endpoints must keep (accounts.single_sign_on).

Standard library only: config/settings.py calls check_settings while Django is still loading.

Every address of the provider is https. Plain http is accepted only for a provider on this machine's
loopback address while DEBUG is on (a developer's own provider beside the application), and then
only when the issuer itself is such an address: an https issuer never has an http endpoint.
"""

import re
from urllib.parse import urlsplit

AUTH_METHODS = frozenset({"client_secret_basic", "client_secret_post"})
# The prompt values a sign-in may send (OpenID Connect Core 1.0 section 3.1.2.1); "none" would
# never show the provider's sign-in, so it is not one of them.
PROMPTS = frozenset({"login", "consent", "select_account"})
ISSUER_LENGTH = 255
URL_LENGTH = 2048
# A host name as DNS writes it: labels of letters, digits and hyphens.
HOST = re.compile(
    r"(?=.{1,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*"
)
# The characters a URL may hold as written (RFC 3986 sections 2.2 and 2.3, with "%" for a
# percent-encoded one): no space, no control character, nothing outside ASCII.
URL_CHARACTERS = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+")
PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
# Each part, with what RFC 3986 lets it hold unencoded: the host a registered name (section 3.2.2)
# or an IP literal in brackets, then an optional port; the path segments pchar (section 3.3); the
# query pchar, "/" and "?" (section 3.4). Square brackets belong to an IP literal only.
_PCHAR = r"A-Za-z0-9\-._~!$&'()*+,;=:@%"
NETLOC = re.compile(r"([A-Za-z0-9\-._~!$&'()*+,;=%]+|\[[0-9A-Fa-f:.]+\])(:[0-9]*)?")
PATH = re.compile(rf"[{_PCHAR}/]*")
QUERY = re.compile(rf"[{_PCHAR}/?]*")
LOOPBACK = frozenset({"localhost", "127.0.0.1"})


def _parts(value):
    """The URL's parts when `value` is a well-formed absolute URL with a host, no user information
    and no fragment, written only in URL characters; else None."""
    if not isinstance(value, str) or not value or len(value) > URL_LENGTH:
        return None
    if not URL_CHARACTERS.fullmatch(value) or PERCENT.search(value):
        return None
    try:
        url = urlsplit(value)
        url.port  # noqa: B018 - raises ValueError for a port that is not a number
    except ValueError:
        return None
    # "#" itself, even with nothing after it, is a fragment.
    if not url.hostname or url.username is not None or url.password is not None or "#" in value:
        return None
    if not (
        NETLOC.fullmatch(url.netloc) and PATH.fullmatch(url.path) and QUERY.fullmatch(url.query)
    ):
        return None
    return url


def loopback_http(value):
    """Whether `value` is a well-formed plain http address on this machine's loopback address."""
    url = _parts(value)
    return url is not None and url.scheme == "http" and url.hostname in LOOPBACK


def secure_url(value, *, loopback=False):
    """Whether `value` is a well-formed https address; with `loopback`, also a plain http one on
    this machine's loopback address."""
    url = _parts(value)
    if url is None:
        return False
    return url.scheme == "https" or (loopback and loopback_http(value))


def check_settings(*, issuer, scopes, auth_method, prompt, hosts, debug=False):
    """Raise RuntimeError, naming the setting, for a configuration single sign-on cannot use."""
    if len(issuer) > ISSUER_LENGTH or not secure_url(issuer, loopback=debug) or "?" in issuer:
        raise RuntimeError(
            "OIDC_ISSUER must be an https address written in URL characters, without a query or "
            f"fragment, at most {ISSUER_LENGTH} characters (plain http only on localhost with "
            "DEBUG on)."
        )
    if "openid" not in scopes:
        raise RuntimeError("OIDC_SCOPES must include openid.")
    if auth_method not in AUTH_METHODS:
        raise RuntimeError(
            "OIDC_TOKEN_AUTH_METHOD must be client_secret_basic or client_secret_post."
        )
    if not set(prompt.split()) <= PROMPTS:
        raise RuntimeError("OIDC_PROMPT may hold only login, consent and select_account.")
    for host in hosts:
        if not HOST.fullmatch(host):
            raise RuntimeError(
                f"OIDC_ENDPOINT_HOSTS holds a value that is not a host name: {host!r}."
            )
