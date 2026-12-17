"""Cases and signed reports read by clients, within the portal page's one reading.

Each order or explicit portal copy must match the reader's current organization and grant.
After sign-out only the frozen destinations of the requested version can grant copy access.
The staff selectors stay separate.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.contrib.postgres.expressions import ArraySubquery
from django.db.models import Case as Conditional
from django.db.models import Exists, F, OuterRef, Q, Subquery, TextField, When
from django.db.models.functions import Cast
from django.views.decorators.debug import sensitive_variables

from cases.days import laboratory_date, laboratory_zone
from cases.models import Case
from cases.status import ACCESSIONED, closed, with_status
from core.dashboards import laboratory_time
from core.models import AccessCapacity, AccessKind, AccessRecord
from reports.content import laboratory_display
from reports.delivery_selectors import open_portal_copies, signed_portal_copies
from reports.models import ReportVersion, VersionKind
from reports.selectors import RECORDED_SIGNED_AT, with_signed_summary_flags
from reports.stage import SIGNED_OUT
from requisitions.status import holds

from .portal import access_and_sites, client_scope

IN_PROGRESS = "in-progress"
ON_HOLD = "on-hold"
UNOPENED = "not-opened"
ADDENDUM_OR_AMENDED = "addendum-or-amended"
QUEUES = (
    ("", "All cases"),
    (IN_PROGRESS, "In progress"),
    (ON_HOLD, "On hold"),
    (UNOPENED, "Not opened by me"),
    (ADDENDUM_OR_AMENDED, "Addendum or amended"),
)
CASE_FIELDS = (
    "pk",
    "number",
    "is_demonstration",
    "patient_id",
    "patient__is_demonstration",
    "patient__family_name",
    "patient__given_names",
    "collected_on",
)
VERSION_CASE_PATH = "report__case__"


class _Scope:
    """Apply one grant separately to the order and each possible copy destination."""

    def __init__(self, user):
        self.user = user
        self.grant, self.sites = access_and_sites(user)

    def _granted(self, rows):
        if self.grant is None:
            return rows.none()
        rows = client_scope(rows, self.user)
        if self.grant.whole_organization:
            return rows
        return rows.filter(site__in=self.sites)

    def cases(self, queue=""):
        ordered = self._granted(Case.objects.filter(pk=OuterRef("pk")))
        pending = self._granted(open_portal_copies().filter(case_id=OuterRef("pk")))
        issued = self._granted(
            signed_portal_copies().filter(version__report__case_id=OuterRef("pk"))
        )
        cases = (
            Case.objects.filter(cancelled_at__isnull=True)
            .alias(ordered=Exists(ordered))
            .filter(Q(ordered=True) | Exists(pending) | Exists(issued))
        )
        if queue == IN_PROGRESS:
            return cases.exclude(closed())
        if queue == ON_HOLD:
            oldest = _case_holds().values("raised_at")[:1]
            return cases.annotate(oldest_hold=Subquery(oldest)).filter(oldest_hold__isnull=False)
        return cases

    def versions(self):
        ordered = self._granted(Case.objects.filter(pk=OuterRef("report__case_id")))
        issued = self._granted(signed_portal_copies().filter(version_id=OuterRef("pk")))
        return (
            ReportVersion.objects.filter(report__case__cancelled_at__isnull=True)
            .alias(ordered=Exists(ordered))
            .filter(Q(ordered=True) | Exists(issued))
        )


def portal_cases(user):
    """One row per available case, even when several paths grant access."""
    return _Scope(user).cases()


def in_progress(user):
    """Received cases still open, including those with a hold."""
    return _Scope(user).cases(IN_PROGRESS)


def held_cases(user):
    """One row per available held case, including holds on any of its parts."""
    return _Scope(user).cases(ON_HOLD)


def portal_versions(user):
    """Permission to read a case or a different version never grants this download."""
    return _Scope(user).versions()


def _case_holds():
    return holds(OuterRef("pk")).order_by("raised_at", "pk")


def report_window_start(now):
    """Midnight 29 laboratory dates ago, including any intervening clock change."""
    first_date = laboratory_date(now) - timedelta(days=29)
    return datetime.combine(first_date, time.min, tzinfo=laboratory_zone())


def _recent_reports(user, now):
    """One row per visible version signed today or in the preceding 29 laboratory dates."""
    return portal_versions(user).filter(signed_at__gte=report_window_start(now), signed_at__lte=now)


def unopened_reports(user, now):
    """Recent report versions the account has neither read nor downloaded."""
    opened = AccessRecord.objects.filter(
        account_id=user.pk,
        capacity=AccessCapacity.CLIENT,
        kind__in=(AccessKind.RECORD, AccessKind.FILE),
        object_type=ReportVersion._meta.label_lower,
        object_id=Cast(OuterRef("pk"), TextField()),
        occurred_at__gt=OuterRef("signed_at"),
    )
    return _recent_reports(user, now).exclude(Exists(opened))


def additional_reports(user, now):
    """Recent addenda and amendments, including versions the account has already opened."""
    return _recent_reports(user, now).filter(kind__in=(VersionKind.ADDENDUM, VersionKind.AMENDMENT))


REPORT_QUEUES = {UNOPENED: unopened_reports, ADDENDUM_OR_AMENDED: additional_reports}


@sensitive_variables()
def _searched(rows, search, case_path=""):
    """Project, search and sort the same reference, hidden even for a copy at another site."""
    rows = rows.annotate(
        reference=Conditional(When(ordered=True, then=F(f"{case_path}submitter_reference")))
    )
    if not search:
        return rows
    match = Q(**{f"{case_path}number__iexact": search}) | Q(reference__iexact=search)
    name = Q()
    for word in search.replace(",", " ").split():
        name &= Q(**{f"{case_path}patient__family_name__icontains": word}) | Q(
            **{f"{case_path}patient__given_names__icontains": word}
        )
    return rows.filter(match | name)


@sensitive_variables()
def case_rows(user, search="", queue=""):
    scope = _Scope(user)
    cases = scope.cases(queue)
    latest = scope.versions().filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    return with_status(_searched(cases, search)).values(
        *CASE_FIELDS,
        "reference",
        "status",
        current=Subquery(latest.values("number")[:1]),
        hold_reasons=ArraySubquery(_case_holds().values("reason_name")),
    )


@sensitive_variables()
def report_rows(rows, search=""):
    rows = _searched(rows, search, VERSION_CASE_PATH)
    return rows.values(
        "number",
        "kind",
        "signed_at",
        "reference",
        *(VERSION_CASE_PATH + name for name in CASE_FIELDS),
    )


@sensitive_variables()
def report_case_facts(row):
    """Present the case with the specific version counted, which may not be its latest one."""
    return {
        **{name: row[VERSION_CASE_PATH + name] for name in CASE_FIELDS},
        "reference": row["reference"],
        "status": SIGNED_OUT,
        "current": row["number"],
        "report_kind": VersionKind(row["kind"]).label,
        "signed_at": row["signed_at"],
    }


@dataclass(frozen=True)
class CaseRow:
    pk: int
    number: str
    is_demonstration: bool
    patient_name: str
    patient_is_demonstration: bool
    reference: str | None
    collected_on: date
    status: str
    tone: str
    hold_reasons: tuple[str, ...]
    current: str | None
    report_kind: str
    signed_at: datetime | None
    signed_display: str

    @property
    def copy_only(self):
        # An order with no reference has an empty string. Only a withheld reference is null.
        return self.reference is None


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
        reference=row["reference"],
        collected_on=row["collected_on"],
        status=status,
        tone=tone,
        hold_reasons=hold_reasons,
        current=row["current"],
        report_kind=row.get("report_kind", ""),
        signed_at=row.get("signed_at"),
        signed_display=laboratory_time(row.get("signed_at")),
    )


def signed_versions(user, case_id):
    """Visible versions newest first, with links confined to that same set."""
    versions = list(
        with_signed_summary_flags(portal_versions(user))
        .filter(report__case_id=case_id)
        .order_by("-sequence")
        .values(
            "pk",
            "number",
            "kind",
            "sequence",
            "supplements_id",
            "replaces_id",
            "summary_corrected",
            "summary_withdrawn",
            recorded_signed_at=RECORDED_SIGNED_AT,
            signer=F("signoff__signer_name"),
        )
    )
    by_id = {version["pk"]: version for version in versions}
    additions = defaultdict(list)
    replacements = {}
    latest_amendment = next(
        (version for version in versions if version["kind"] == VersionKind.AMENDMENT), None
    )
    # Walk forward so a visible amendment can inherit its target's added findings.
    for version in reversed(versions):
        target = by_id.get(version.pop("supplements_id"))
        replaced = by_id.get(version.pop("replaces_id"))
        if target is not None:
            additions[target["pk"]].append(version["number"])
        if replaced is not None:
            replacements[replaced["pk"]] = version["number"]
        corrected = version.pop("summary_corrected")
        withdrawn = version.pop("summary_withdrawn")
        if corrected:
            version["has_withdrawal_explanation"] = withdrawn
            version["has_added_findings"] = not withdrawn
        else:
            version["has_withdrawal_explanation"] = bool(
                replaced and replaced["has_withdrawal_explanation"]
            )
            version["has_added_findings"] = version["kind"] == VersionKind.ADDENDUM or bool(
                replaced and replaced["has_added_findings"]
            )
        version["target_number"] = target["number"] if target is not None else None
        version["replaces_number"] = replaced["number"] if replaced is not None else None

    for index, version in enumerate(versions):
        pk = version["pk"]
        version["signed_display"] = laboratory_display(version["recorded_signed_at"])
        version["kind_label"] = VersionKind(version.pop("kind")).label
        version["latest"] = index == 0
        version["addenda"] = tuple(reversed(additions[pk]))
        version["replacement_number"] = replacements.get(pk)
        version["shared_current"] = version is latest_amendment
        version["shared_earlier"] = (
            latest_amendment is not None and version["sequence"] < latest_amendment["sequence"]
        )
    return versions
