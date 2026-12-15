"""Keep receipt, draft and call-log access independent."""

from django.core.exceptions import PermissionDenied

from accounts.models import User
from accounts.roles import SIGN_OUT_CAPABILITY, roles_and_capabilities
from cases.permissions import KEEPER_ROLES
from reports.call_selectors import can_log
from signout.permissions import can_read_drafts, can_take


def reader(user):
    """Authorization must not rely on the account state at page load."""
    if (
        not getattr(user, "is_authenticated", False)
        or not user.is_active
        or user.client_id is not None
    ):
        raise PermissionDenied
    current = User.objects.filter(pk=user.pk, is_active=True, client_id=None).first()
    if current is None:
        raise PermissionDenied
    return current


def permissions(user, assigned_to):
    roles, capabilities = roles_and_capabilities(user)
    assigned = user.pk == assigned_to and can_take(user)
    return {
        "can_log": can_log(user),
        "can_read_drafts": can_read_drafts(roles),
        "can_accession": bool(roles.intersection(KEEPER_ROLES)),
        "can_report": assigned,
        "can_review": assigned and SIGN_OUT_CAPABILITY in capabilities,
    }
