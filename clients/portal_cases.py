"""Cases and signed reports read by clients, within the portal page's one reading.

The ordering organization and current grant decide every read. A site grant covers only the
active sites it names. There are no client-submitted cases. The staff selectors stay separate.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import Exists, F, OuterRef, Q, Subquery, TextField
from django.db.models.functions import Cast
from django.views.decorators.debug import sensitive_variables

from cases.days import laboratory_date, laboratory_zone
from cases.models import Case
from cases.status import ACCESSIONED, closed, with_status
from core.dashboards import laboratory_time
from core.models import AccessCapacity, AccessKind, AccessRecord
from reports.content import laboratory_display
from reports.models import ReportVersion
from reports.selectors import RECORDED_SIGNED_AT
from reports.stage import SIGNED_OUT
from requisitions.status import holds

from .portal import client_scope, current_access, grants_in_force, portal_sites

IN_PROGRESS = "in-progress"
ON_HOLD = "on-hold"
UNOPENED = "not-opened"
QUEUES = (
    ("", "All cases"),
    (IN_PROGRESS, "In progress"),
    (ON_HOLD, "On hold"),
    (UNOPENED, "Not opened by me"),
)
CASE_FIELDS = (
    "pk",
    "number",
    "is_demonstration",
    "patient_id",
    "patient__is_demonstration",
    "patient__family_name",
    "patient__given_names",
    "submitter_reference",
    "collected_on",
)
VERSION_CASE_PATH = "report__case__"


def portal_cases(user):
    """Cases this account may see, for pages, searches and counts."""
    grant = current_access(user)
    if grant is None:
        return Case.objects.none()
    cases = client_scope(Case.objects.filter(cancelled_at__isnull=True), user)
    if grant.whole_organization:
        return cases
    return cases.filter(site__in=portal_sites(user))


def grants_for_case(case):
    """The reverse of portal_cases for accounts of the ordering organization."""
    grants = grants_in_force(case.client_id).filter(
        user__is_active=True, user__client_id=case.client_id
    )
    if case.cancelled_at is not None:
        return grants.none()
    scope = Q(whole_organization=True)
    if case.site_id is not None:
        scope |= Q(sites__pk=case.site_id, sites__client_id=case.client_id, sites__is_active=True)
    return grants.filter(scope)


def portal_versions(user):
    """Only signed versions exist, released as soon as the signature commits."""
    return ReportVersion.objects.filter(report__case__in=portal_cases(user))


def in_progress(user):
    """Received cases still open, including cases whose only work so far is receipt."""
    return portal_cases(user).exclude(closed())


def _case_holds():
    return holds(OuterRef("pk")).order_by("raised_at", "pk")


def held_cases(user):
    """One row per available held case, including holds on any of its parts."""
    oldest = _case_holds().values("raised_at")[:1]
    return (
        portal_cases(user).annotate(oldest_hold=Subquery(oldest)).filter(oldest_hold__isnull=False)
    )


def report_window_start(now):
    """Midnight 29 laboratory dates ago, including any intervening clock change."""
    first_date = laboratory_date(now) - timedelta(days=29)
    return datetime.combine(first_date, time.min, tzinfo=laboratory_zone())


def unopened_reports(user, now):
    """One row per version signed today or in the preceding 29 laboratory dates, through now."""
    opened = AccessRecord.objects.filter(
        account_id=user.pk,
        capacity=AccessCapacity.CLIENT,
        kind__in=(AccessKind.RECORD, AccessKind.FILE),
        object_type=ReportVersion._meta.label_lower,
        object_id=Cast(OuterRef("pk"), TextField()),
        occurred_at__gt=OuterRef("signed_at"),
    )
    return (
        portal_versions(user)
        .filter(signed_at__gte=report_window_start(now), signed_at__lte=now)
        .exclude(Exists(opened))
    )


@sensitive_variables()
def _searched(rows, search, case_path=""):
    """Match a complete number or reference, or every word in the names actually displayed."""
    if not search:
        return rows
    match = Q(**{f"{case_path}number__iexact": search}) | Q(
        **{f"{case_path}submitter_reference__iexact": search}
    )
    name = Q()
    for word in search.replace(",", " ").split():
        name &= Q(**{f"{case_path}patient__family_name__icontains": word}) | Q(
            **{f"{case_path}patient__given_names__icontains": word}
        )
    return rows.filter(match | name)


@sensitive_variables()
def case_rows(user, search="", queue=""):
    select = {IN_PROGRESS: in_progress, ON_HOLD: held_cases}.get(queue, portal_cases)
    cases = select(user)
    # These subqueries return only the current version number and frozen reason labels.
    latest = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    return with_status(_searched(cases, search)).values(
        *CASE_FIELDS,
        "status",
        current=Subquery(latest.values("number")[:1]),
        hold_reasons=ArraySubquery(_case_holds().values("reason_name")),
    )


@sensitive_variables()
def unopened_rows(user, now, search=""):
    rows = _searched(unopened_reports(user, now), search, VERSION_CASE_PATH)
    return rows.values("number", "signed_at", *(VERSION_CASE_PATH + name for name in CASE_FIELDS))


@sensitive_variables()
def unopened_case_facts(row):
    """Present the case with the specific version counted, which may not be its latest one."""
    return {
        **{name: row[VERSION_CASE_PATH + name] for name in CASE_FIELDS},
        "status": SIGNED_OUT,
        "current": row["number"],
        "signed_at": row["signed_at"],
    }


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
    hold_reasons: tuple[str, ...]
    current: str | None
    signed_at: datetime | None
    signed_display: str


@sensitive_variables()
def case_row(row):
    """Public facts only, without the patient key or the laboratory's internal stage."""
    status, tone = {
        ACCESSIONED: ("Received", "info"),
        SIGNED_OUT: ("Signed out", "success"),
    }.get(row["status"], ("In progress", "progress"))
    hold_reasons = tuple(row.get("hold_reasons", ()))
    if hold_reasons:
        status, tone = "On hold", "hold"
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
        hold_reasons=hold_reasons,
        current=row["current"],
        signed_at=row.get("signed_at"),
        signed_display=laboratory_time(row.get("signed_at")),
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
