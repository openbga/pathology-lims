"""A pathologist keeps their own text. Supervisors (including admins) keep shared text."""

from django.core.exceptions import PermissionDenied

from accounts.roles import expand_roles
from signout.permissions import is_pathologist, own_roles

from .models import Scope

SHARED_KEEPER = "supervisor"


def management_scopes(user):
    """Actual Pathologist membership gives personal access, even for dual-role users."""
    if user is None:
        return ()
    roles = own_roles(user)
    scopes = []
    if is_pathologist(roles):
        scopes.append(Scope.PERSONAL)
    if SHARED_KEEPER in expand_roles(roles):
        scopes.append(Scope.SHARED)
    return tuple(scopes)


def require_management(user):
    scopes = management_scopes(user)
    if not scopes:
        raise PermissionDenied("Your role does not permit managing text snippets.")
    return scopes


def require_scope(user, scope):
    if scope not in require_management(user):
        raise PermissionDenied("Your role does not permit managing this kind of snippet.")
