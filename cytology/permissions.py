"""Cytotechnologists record work. Staff who review drafts can also read that work."""

from django.core.exceptions import PermissionDenied

from accounts.roles import (
    RESCREEN_CYTOLOGY_CAPABILITY,
    ROLES,
    SIGN_OUT_CAPABILITY,
    SUPERVISE_CYTOLOGY_CAPABILITY,
    has_role,
    require_role,
    roles_and_capabilities,
)
from signout.permissions import DRAFT_READERS, can_take, own_roles

SCREEN_ROLES = ("cytotechnologist",)
REVIEW_ROLES = (*SCREEN_ROLES, *DRAFT_READERS)


def can_screen(user):
    return has_role(user, *SCREEN_ROLES)


def can_correlate(user):
    roles, capabilities = roles_and_capabilities(user)
    return bool(roles.intersection(ROLES)) and SUPERVISE_CYTOLOGY_CAPABILITY in capabilities


def can_rescreen(user):
    roles, capabilities = roles_and_capabilities(user)
    return bool(roles.intersection(ROLES)) and RESCREEN_CYTOLOGY_CAPABILITY in capabilities


def can_record_workload(user):
    roles, capabilities = roles_and_capabilities(user)
    return bool(roles.intersection(SCREEN_ROLES)) or (
        bool(roles.intersection(ROLES)) and RESCREEN_CYTOLOGY_CAPABILITY in capabilities
    )


def require_workload_recorder(user):
    if not can_record_workload(user):
        raise PermissionDenied("Workload records require screening or rescreening access.")


def require_screener(user):
    require_role(user, *SCREEN_ROLES)


def can_review(user):
    return has_role(user, *REVIEW_ROLES)


def require_reviewer(user):
    require_role(user, *REVIEW_ROLES)


def is_direct_screener(user):
    return bool(own_roles(user).intersection(SCREEN_ROLES))


def can_confirm_screening(user, capabilities=None):
    if capabilities is None:
        _, capabilities = roles_and_capabilities(user)
    return {SIGN_OUT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY} <= capabilities and can_take(user)
