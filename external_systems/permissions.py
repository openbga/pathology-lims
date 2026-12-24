"""Who keeps the register of external systems and who links slides to their images. Views and
services both check these. Every staff role that reads a case opens the images of its slides and
reads its identifiers from other systems, which the staff who accession cases record
(cases.permissions)."""

from accounts.roles import has_role, require_role
from histology.permissions import CUT_ROLES

KEEPER_ROLES = ("admin",)
# The people who cut, stain and check the slides (the admin role does this work too).
LINK_ROLES = CUT_ROLES


def require_keeper(user):
    require_role(user, *KEEPER_ROLES)


def can_link(user):
    return has_role(user, *LINK_ROLES)


def require_linker(user):
    require_role(user, *LINK_ROLES)
