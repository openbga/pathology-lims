"""The case stage this app adds (cases.status): Signed out, once the case has its original report
version. A closed stage: a case there is no longer open, so it leaves the worklist, the
unassigned list, the case list's Open choice and the dashboards' work in progress, and the
services of open cases (assignment, diagnosis drafts) refuse it."""

from django.db.models import Exists, OuterRef, Q

SIGNED_OUT = "signed_out"
SIGNED_OUT_LABEL = "Signed out"


def original_versions():
    """Original versions of the outer case (OuterRef("pk") on Case)."""
    from .models import ReportVersion, VersionKind

    return ReportVersion.objects.filter(report__case_id=OuterRef("pk"), kind=VersionKind.ORIGINAL)


def signed_out():
    """On Case: the case has its original report version."""
    return Q(Exists(original_versions()))
