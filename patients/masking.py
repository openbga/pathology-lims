"""How a patient's identifier is shown before it is revealed, and the keyed digest that stands
for an identifier wherever the value itself must not go.

Pure functions; no database and no request.
"""

import hashlib
import hmac

from django.conf import settings
from django.views.decorators.debug import sensitive_variables

MASK = "·" * 4  # ····
SHOWN = 4  # characters shown after the mask
# Below this length the last four characters are too much of the value: the mask alone is shown.
SHOW_FROM = 8
DIGEST_SALT = b"patients.identifier-digest"


@sensitive_variables()
def mask(value):
    """`····4821` from a value of at least eight characters; `····` for a shorter one."""
    value = (value or "").strip()
    if len(value) < SHOW_FROM:
        return MASK
    return f"{MASK}{value[-SHOWN:]}"


@sensitive_variables()
def key_digest(key):
    """HMAC-SHA256 of an identifier's matching key (clients.models.identifier_key), keyed by the
    deployment's SECRET_KEY: the same key gives the same digest within a deployment, so a signed
    confirmation can name an identifier without carrying it."""
    secret = hmac.new(settings.SECRET_KEY.encode(), DIGEST_SALT, hashlib.sha256).digest()
    return hmac.new(secret, (key or "").encode(), hashlib.sha256).hexdigest()
