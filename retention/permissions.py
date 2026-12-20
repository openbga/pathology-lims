"""Every staff role reads the rules and a case's retention. The reference lists' keepers
(catalog.permissions: supervisors, and administrators through their operational roles) keep the
rules and place and release holds, checked again in the services on the account as they hold it."""

from catalog.permissions import KEEPER_ROLES, can_keep_catalog, require_catalog_keeper

__all__ = ["KEEPER_ROLES", "can_keep", "require_keeper"]


def can_keep(user):
    return can_keep_catalog(user)


def require_keeper(user):
    require_catalog_keeper(user)
