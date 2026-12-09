"""Who works with patients. Views and services both check these.

Every staff role reads a patient's number, sex, age and status. Accessioning and client services
and the laboratory supervisor (and the administrator, who does their work) record patients, add
identifiers and deactivate or reactivate a patient. A patient's identifying details (names, date
of birth, address, phone, identifiers) are shown only to staff who also hold "Can view patient
information" (core.patient_information.may_view), one reveal at a time; correcting them, or
deactivating or reactivating an identifier, shows them, so it needs both.
"""

from django.core.exceptions import PermissionDenied

from accounts.roles import CAPABILITIES, PATIENT_CAPABILITY, ROLES, has_role, require_role
from core.patient_information import may_view

# Staff who record patients and change them.
KEEPER_ROLES = ("supervisor", "client_services")
NEEDS_PERMISSION = f"This needs an explicit permission: {CAPABILITIES[PATIENT_CAPABILITY]}."


def can_keep_patients(user):
    return has_role(user, *KEEPER_ROLES)


def require_patient_keeper(user):
    require_role(user, *KEEPER_ROLES)


def reading_may_see(roles, capabilities):
    """From one reading of an account (accounts.roles.roles_and_capabilities, as a page's menu
    reads it): a laboratory role and the permission to see patient information. A group outside
    the laboratory's roles is no role (core.patient_information.may_view says the same)."""
    return bool(set(roles) & set(ROLES)) and PATIENT_CAPABILITY in capabilities


def require_viewer(user):
    """A laboratory role and the permission to see patient information (may_view)."""
    if not may_view(user):
        raise PermissionDenied(NEEDS_PERMISSION)


def can_correct_patients(user):
    """A keeper who may also see what a correction shows."""
    return can_keep_patients(user) and may_view(user)


def require_patient_corrector(user):
    require_patient_keeper(user)
    require_viewer(user)
