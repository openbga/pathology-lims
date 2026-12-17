"""Who works with client organizations and their clinicians. Views and services both check these."""

from django.core.exceptions import PermissionDenied

from accounts.roles import has_role, require_role

# Staff who create and change client organizations and their contacts. Every staff role reads them.
MANAGE_ROLES = ("supervisor", "client_services")
# Staff who record and change ordering clinicians, their identifiers and where they work: the
# same roles. Every staff role reads them.
CLINICIAN_ROLES = MANAGE_ROLES
# Staff who keep the laboratory's list of identifier schemes. Every staff role reads it.
SCHEME_ROLES = ("supervisor",)


def require_client(user):
    if user is None or not user.is_active or user.client_id is None:
        raise PermissionDenied("The client portal is for client accounts.")


def can_manage_clients(user):
    return has_role(user, *MANAGE_ROLES)


def require_client_manager(user):
    require_role(user, *MANAGE_ROLES)


def can_keep_clinicians(user):
    return has_role(user, *CLINICIAN_ROLES)


def require_clinician_keeper(user):
    require_role(user, *CLINICIAN_ROLES)


def can_keep_schemes(user):
    return has_role(user, *SCHEME_ROLES)


def require_scheme_keeper(user):
    require_role(user, *SCHEME_ROLES)
