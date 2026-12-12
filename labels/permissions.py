"""Either bench prints labels. Only supervisors set the stock and what it carries."""

from accounts.roles import has_role, require_role
from histology.permissions import CUT_ROLES, GROSS_ROLES

PRINT_ROLES = (*GROSS_ROLES, *CUT_ROLES)
MANAGE_ROLES = ("supervisor",)


def can_print(user):
    return has_role(user, *PRINT_ROLES)


def require_printer(user):
    require_role(user, *PRINT_ROLES)


def can_manage(user):
    return has_role(user, *MANAGE_ROLES)


def require_manager(user):
    require_role(user, *MANAGE_ROLES)
