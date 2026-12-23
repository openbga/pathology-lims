"""Staff who accession cases enter paper receipts and match them. A supervisor also resolves what
is left and closes the list. outages.services checks each again on the account as it holds it."""

from accounts.roles import has_role, require_role
from cases.permissions import can_accession, require_accessioner

RESOLVER_ROLES = ("supervisor",)
can_read = can_accession
require_reader = require_accessioner


def can_resolve(user):
    return has_role(user, *RESOLVER_ROLES)


def require_resolver(user):
    require_role(user, *RESOLVER_ROLES)
