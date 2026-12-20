"""Every staff role reads the archive: its boxes, what each holds and where an item is filed.
Histotechnologists and laboratory supervisors (and administrators, through their operational
roles) add and move boxes and file and remove blocks and slides, checked again in archive.services
on the account as the change holds it."""

from accounts.roles import has_role, require_role

FILE_ROLES = ("histotechnologist", "supervisor")


def can_file(user):
    return has_role(user, *FILE_ROLES)


def require_filer(user):
    require_role(user, *FILE_ROLES)
