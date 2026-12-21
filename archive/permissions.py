"""Every staff role reads the archive: its boxes, what each holds and where an item is filed.
Histotechnologists and laboratory supervisors (and administrators, through their operational
roles) add and move boxes and file and remove blocks and slides, checked again in archive.services
on the account as the change holds it. A staff account holding Can authorize disposal authorizes
and cancels disposals; filers record that a disposal was carried out (archive.disposals)."""

from accounts.roles import (
    AUTHORIZE_DISPOSAL_CAPABILITY,
    ROLES,
    has_capability,
    has_role,
    require_capability,
    require_role,
    require_staff,
)

FILE_ROLES = ("histotechnologist", "supervisor")


def can_file(user):
    return has_role(user, *FILE_ROLES)


def require_filer(user):
    require_role(user, *FILE_ROLES)


def can_authorize_disposal(user):
    """A staff account holding Can authorize disposal: it authorizes a batch of blocks and slides
    for disposal and cancels one not yet carried out (archive.disposals)."""
    return has_role(user, *ROLES) and has_capability(user, AUTHORIZE_DISPOSAL_CAPABILITY)


def require_disposal_authorizer(user):
    require_staff(user)
    require_capability(user, AUTHORIZE_DISPOSAL_CAPABILITY)
