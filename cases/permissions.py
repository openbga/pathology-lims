"""Staff case access. Every staff role can read a case. Client services and supervisors
accession cases and attach files. An administrator has both operational roles. Requisition
downloads and container-label reveals also require explicit patient-information access."""

from accounts.roles import has_role, require_role

# Staff who accession cases.
KEEPER_ROLES = ("supervisor", "client_services")


def can_accession(user):
    return has_role(user, *KEEPER_ROLES)


def require_accessioner(user):
    require_role(user, *KEEPER_ROLES)
