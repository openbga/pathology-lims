"""Who records the results of clinical tests, and who reads them.

Recording and correcting need Can record clinical results, held by a staff account whatever its
role: the laboratory names the people who perform its tests, and no role implies the grant.
Laboratory supervisors and pathologists (and administrators, through their operational roles) read
the results with them. Other staff roles see that a result was recorded, not what it says, because
nobody has reviewed it yet. The staff who accession cases order tests and cancel orders
(cases.permissions)."""

from django.core.exceptions import PermissionDenied

from accounts.roles import (
    RECORD_RESULTS_CAPABILITY,
    ROLES,
    has_capability,
    has_role,
    require_capability,
    require_staff,
)

READER_ROLES = ("supervisor", "pathologist")


def can_record(user):
    return has_role(user, *ROLES) and has_capability(user, RECORD_RESULTS_CAPABILITY)


def require_recorder(user):
    require_staff(user)
    require_capability(user, RECORD_RESULTS_CAPABILITY)


def can_read_results(user):
    return has_role(user, *READER_ROLES) or can_record(user)


def require_result_reader(user):
    if not can_read_results(user):
        raise PermissionDenied("Your role does not permit this action.")
