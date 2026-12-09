"""Who keeps the laboratory's reference lists. Views and services both check these. Every staff
role reads them."""

from accounts.roles import has_role, require_role

# Staff who add, correct and retire reference list records (the admin role does this work too).
KEEPER_ROLES = ("supervisor",)


def can_keep_catalog(user):
    return has_role(user, *KEEPER_ROLES)


def require_catalog_keeper(user):
    require_role(user, *KEEPER_ROLES)
