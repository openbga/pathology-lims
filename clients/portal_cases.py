"""Cases and signed reports read by clients, within the portal page's one reading.

The ordering organization and current grant decide every read. A site grant covers only the
active sites it names. There are no client-submitted cases. The staff selectors stay separate.
"""

from dataclasses import dataclass
from datetime import date

from django.db.models import F, OuterRef, Q, Subquery
from django.views.decorators.debug import sensitive_variables

from cases.models import Case
from cases.status import ACCESSIONED, with_status
from reports.content import laboratory_display
from reports.models import ReportVersion
from reports.selectors import RECORDED_SIGNED_AT
from reports.stage import SIGNED_OUT

from .portal import client_scope, current_access, portal_sites


def portal_cases(user):
    """Cases this account may see, for pages, searches and counts."""
    grant = current_access(user)
    if grant is None:
        return Case.objects.none()
    cases = client_scope(Case.objects.filter(cancelled_at__isnull=True), user)
    if grant.whole_organization:
        return cases
    return cases.filter(site__in=portal_sites(user))


def portal_versions(user):
    """Only signed versions exist, released as soon as the signature commits."""
    return ReportVersion.objects.filter(report__case__in=portal_cases(user))


@sensitive_variables()
def case_rows(user, search=""):
    """Match a complete number or reference, or every word in the names actually displayed."""
    cases = portal_cases(user)
    if search:
        match = Q(number__iexact=search) | Q(submitter_reference__iexact=search)
        name = Q()
        for word in search.replace(",", " ").split():
            name &= Q(patient__family_name__icontains=word) | Q(
                patient__given_names__icontains=word
            )
        cases = cases.filter(match | name)
    # A correlated subquery of the already scoped case. No file, content or history is loaded.
    latest = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    return with_status(cases).values(
        "pk",
        "number",
        "is_demonstration",
        "patient_id",
        "patient__is_demonstration",
        "patient__family_name",
        "patient__given_names",
        "submitter_reference",
        "collected_on",
        "status",
        current=Subquery(latest.values("number")[:1]),
    )


@dataclass(frozen=True)
class CaseRow:
    pk: int
    number: str
    is_demonstration: bool
    patient_name: str
    patient_is_demonstration: bool
    reference: str
    collected_on: date
    status: str
    tone: str
    current: str | None


@sensitive_variables()
def case_row(row):
    """Public facts only, without the patient key or the laboratory's internal stage."""
    status, tone = {
        ACCESSIONED: ("Received", "info"),
        SIGNED_OUT: ("Signed out", "success"),
    }.get(row["status"], ("In progress", "progress"))
    names = (row["patient__family_name"], row["patient__given_names"])
    return CaseRow(
        pk=row["pk"],
        number=row["number"],
        is_demonstration=row["is_demonstration"],
        patient_name=", ".join(part for part in names if part),
        patient_is_demonstration=row["patient__is_demonstration"],
        reference=row["submitter_reference"],
        collected_on=row["collected_on"],
        status=status,
        tone=tone,
        current=row["current"],
    )


def signed_versions(user, case_id):
    """Newest first. The sign-off keeps the signer as printed when the report was issued."""
    versions = list(
        portal_versions(user)
        .filter(report__case_id=case_id)
        .order_by("-sequence")
        .values(
            "pk", "number", recorded_signed_at=RECORDED_SIGNED_AT, signer=F("signoff__signer_name")
        )
    )
    for version in versions:
        version["signed_display"] = laboratory_display(version["recorded_signed_at"])
    return versions
