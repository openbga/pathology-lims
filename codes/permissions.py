"""Who keeps the laboratory's code systems. Views and services both check these. Every staff role
reads them."""

from accounts.roles import has_role, require_role

# Staff who add, correct and retire code systems and load their concepts (the admin role does this
# work too), as for the reference lists (catalog.permissions).
KEEPER_ROLES = ("supervisor",)


def can_keep_codes(user):
    return has_role(user, *KEEPER_ROLES)


def require_code_keeper(user):
    require_role(user, *KEEPER_ROLES)
