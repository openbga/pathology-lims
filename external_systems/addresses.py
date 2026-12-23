"""Web addresses of external systems and of the records in them: pure checks shared by the services
and the pages. An address is https only, without a user name or password, and a record's address is
on its system's own host and port. The application never fetches one: a browser opens it.

Adapted from OpenBGA Lab Ops, links/identifiers.py.
"""

import re
import unicodedata
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError

ADDRESS_MAX = 500
HTTPS_ONLY = "Start the address with https:// in lower case."
INVALID = "Enter a complete web address, such as https://images.example.org/."
UNREADABLE = "Remove the spaces, backslashes and control characters from the address."
CREDENTIALS = "Remove the user name or password from the address."
HOST_ONLY = "Give the system's address without a ? or # part."
# A host as DNS writes it. Anything else (a percent escape, a letter outside ASCII) could be read
# differently by a browser than by this check.
HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")


def _origin(address):
    """The host, in lower case, and port of an https address, or None."""
    try:
        parts = urlsplit(address)
        host, port = (parts.hostname or "").lower(), parts.port or 443
    except ValueError:
        return None
    return (host, port) if parts.scheme == "https" and HOST.fullmatch(host) else None


def check_address(value):
    """`value` without surrounding spaces, or ValidationError."""
    value = value.strip()
    if len(value) > ADDRESS_MAX:
        raise ValidationError(f"Keep the address to {ADDRESS_MAX} characters.")
    if not value.startswith("https://"):
        raise ValidationError(HTTPS_ONLY)
    # Before parsing: urlsplit drops tabs and line breaks, and a browser reads \ as /.
    if any(
        letter == "\\" or letter.isspace() or unicodedata.category(letter)[0] == "C"
        for letter in value
    ):
        raise ValidationError(UNREADABLE)
    origin = _origin(value)
    if origin is None:
        raise ValidationError(INVALID)
    if "@" in urlsplit(value).netloc:
        raise ValidationError(CREDENTIALS)
    return value


def check_system_address(value):
    value = check_address(value)
    if "?" in value or "#" in value:
        raise ValidationError(HOST_ONLY)
    return value


def same_host(address, system_address):
    """Whether `address` is on the system's current host and port."""
    origin = _origin(address)
    return origin is not None and origin == _origin(system_address)
