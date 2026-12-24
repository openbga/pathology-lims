"""Who keeps the laboratory's reference lists. Views and services both check these. Every staff
role reads them, except the remote sites (catalog.views, `keepers_only`)."""

from accounts.roles import has_role, require_role

# Staff who add, correct and retire reference list records (the admin role does this work too).
KEEPER_ROLES = ("supervisor",)


def can_keep_catalog(user):
    return has_role(user, *KEEPER_ROLES)


def require_catalog_keeper(user):
    require_role(user, *KEEPER_ROLES)


def direct_cytotechnologists():
    """A personal release grant requires a direct role, including for administrators."""
    from accounts.models import User

    return User.objects.filter(
        is_active=True, client_id=None, groups__name="cytotechnologist"
    ).order_by("last_name", "first_name", "username", "pk")
