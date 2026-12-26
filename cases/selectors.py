"""Reads of cases for pages, files and the items built on them.

Who may read a case is decided here once, every staff role and no client portal account (the
portal shows reports, a later item), in two scopes:

- `readable_cases(user)`: the cases in the laboratory's work, a cancelled case left out. Every
  queue, worklist, count, dashboard figure and change starts from it (histology's queues,
  cases.services.lock_case_parts and what builds on them), so a cancelled case leaves all of them
  at once, without any of them knowing about cancellation.
- `case_records(user)`: every case, a cancelled one included. The case's own record reads start
  from it: the Cases list (whose status says Cancelled), the case's page with its parts, files,
  reveals and history, and its corrections.

What pages get is a projection, never a Case: a case names its patient, and a template given the
case could reach the patient's marked fields through it. CaseFacts and PartRow hold what every
staff role sees: the case's details, the patient's number and whether it is a demonstration
record, sex and the collection-year age range. The page notes the read (core.access).

For a caller in another app:

- readable_cases(user) -> a composable queryset of the permitted case ids in work (not cancelled);
  case_records(user) -> the same with cancelled cases. Portal and role-less accounts receive
  PermissionDenied.
- case_facts(user, case_id, records=False, clinical=False) -> CaseFacts or None; part_rows(user,
  case_id, records=False) -> rows in letter order; `records=True` reads a cancelled case too (its
  own page), and `clinical=True` a clinical case, for a page that serves those as well;
- cases.status.with_status(queryset) / status_of(user, case): the status worked out from the parts;
- cases.services documents the lock order a change to a case or its parts takes.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db.models import Count, F, OuterRef, Q, Subquery

from accounts.roles import require_staff
from catalog.models import CaseKind
from cytology import coverage, gynecology
from intraoperative.models import Entry
from patients.ages import age_range

from .models import Case, ClinicalSpecimen, Part
from .status import label_of, with_status


def case_records(user):
    """Primary keys of every case this active laboratory staff member may open, cancelled ones
    included: for the case's own record (its page, the Cases list, its files)."""
    if getattr(user, "client_id", None) is not None:
        raise PermissionDenied("Cases are read by laboratory staff.")
    require_staff(user)
    return Case.objects.values_list("pk", flat=True)


def cases_for_patient(user, patient_id):
    """All staff-readable case ids in this patient's merged history, including closed cases.

    Intersect with readable_cases or open_cases where the workflow excludes cancelled or
    signed-out cases. A case's own patient remains the patient recorded on that case.
    """
    from patients.merging import linked_patient_ids

    return case_records(user).filter(patient_id__in=linked_patient_ids(user, patient_id))


def readable_cases(user):
    """Primary keys of the cases in the laboratory's work this active laboratory staff member may
    open: every case but a cancelled one. What lists, counts or changes work starts here."""
    return case_records(user).filter(cancelled_at__isnull=True)


def open_cases(user):
    """Primary keys of the cases in open work this active laboratory staff member may see: every
    case but one that has reached a closed stage (cases.status.closed(): Cancelled, Signed out), by
    the stages' own registered condition. Every list and figure of open work starts here (the bench
    queues, the worklist and Unassigned cases, the case list's Open choice and the dashboards); a
    closed case's own pages read case_records or readable_cases."""
    from .status import closed

    return case_records(user).exclude(closed())


def _scope(user, records):
    return case_records(user) if records else readable_cases(user)


def case_references(user):
    """Number and demonstration mark for a link or an attachment breadcrumb, a cancelled case's
    too (its files stay readable)."""
    return case_records(user).values_list("pk", "number", "is_demonstration", named=True)


# The columns a list row reads: nothing of the patient but its number and demonstration mark.
ROW_COLUMNS = {
    "case_pk": F("pk"),
    "case_number": F("number"),
    "case_is_demonstration": F("is_demonstration"),
    "type_name": F("case_type__name"),
    "patient_pk": F("patient_id"),
    "patient_number": F("patient__number"),
    "patient_is_demonstration": F("patient__is_demonstration"),
    "client_name": F("client__name"),
    "client_pk": F("client_id"),
    "priority_name": F("priority__name"),
    "received": F("received_at"),
    # What the case's due date is worked out from (cases.turnaround).
    "due_type_id": F("case_type_id"),
    "due_priority_id": F("priority_id"),
    "due_collected_on": F("collected_on"),
    "reference": F("submitter_reference"),
}


AGE_COLUMNS = ("age_range_upper_years", "age_estimated")


def list_rows(user):
    """List rows with the collection-year range, status and part count: every case, a cancelled
    one with the status Cancelled."""
    return (
        with_status(case_records(user))
        .annotate(part_count=Count("parts"))
        .values(
            "status",
            "part_count",
            "sex_label",
            *AGE_COLUMNS,
            **ROW_COLUMNS,
        )
    )


def present_rows(rows):
    """A page of Cases list rows as the template shows them: the age range, the status word and
    an open case's due date (cases.turnaround)."""
    from .turnaround import with_due

    presented = []
    for row in rows:
        shown = {key: value for key, value in row.items() if key not in AGE_COLUMNS}
        shown["age"] = age_range(row["age_range_upper_years"], row["age_estimated"])
        shown["status_label"] = label_of(row["status"])
        presented.append(shown)
    return with_due(presented)


@dataclass(frozen=True)
class CaseFacts:
    """What every staff role sees of a case on its page."""

    pk: int
    number: str
    is_demonstration: bool
    status: str
    status_label: str
    case_type: str
    case_kind: str
    cytology_workflow: bool
    gynecology_workflow: bool
    consultation_workflow: bool
    intraoperative_count: int
    patient_pk: int
    patient_number: str
    patient_is_demonstration: bool
    sex: str
    age: str
    client_pk: int
    client: str
    site: str
    clinician_pk: int | None
    clinician: str
    submitter_reference: str
    priority: str
    collected_on: object
    collected_time: object
    received_at: object
    received_by: str
    received_via: str
    clinical_history: str
    clinical_diagnosis: str
    requisition_codes: str
    created_at: object
    created_by: str
    revision: int
    cancelled_at: object = None
    # What its due date is worked out from (cases.turnaround).
    case_type_pk: int | None = None
    priority_pk: int | None = None

    @property
    def clinical_workflow(self):
        """Its parts are specimens for clinical tests: no tissue work and no diagnosis."""
        return self.case_kind == CaseKind.CLINICAL


def _person(first, last, username):
    return " ".join(part for part in (first, last) if part) or (username or "")


def case_facts(user, case_id, records=False, clinical=False):
    """The facts of case `case_id` (CaseFacts), or None: None for a cancelled case unless
    `records` (the case's own page), and for a clinical case unless the page serves those too
    (`clinical`): the tissue and diagnosis pages answer as if it were missing. Reads no marked
    field of the patient."""
    from .models import ReceivedVia

    # History includes voids. Only the current case's count is needed, never the wording.
    entries = (
        Entry.objects.filter(case_id=OuterRef("pk"))
        .order_by()
        .values("case_id")
        .annotate(total=Count("pk"))
    )
    row = (
        with_status(_scope(user, records).filter(pk=case_id))
        .values(
            "pk",
            "number",
            "is_demonstration",
            "status",
            "case_type__name",
            "case_type__kind",
            "patient_id",
            "patient__number",
            "patient__is_demonstration",
            "sex_label",
            *AGE_COLUMNS,
            "client_id",
            "client__name",
            "site__name",
            "ordering_clinician_id",
            "ordering_clinician__given_names",
            "ordering_clinician__family_name",
            "ordering_clinician__credentials",
            "submitter_reference",
            "priority__name",
            "collected_on",
            "collected_time",
            "received_at",
            "received_by__first_name",
            "received_by__last_name",
            "received_by__username",
            "received_via",
            "clinical_history",
            "clinical_diagnosis",
            "requisition_codes",
            "created_at",
            "created_by__first_name",
            "created_by__last_name",
            "created_by__username",
            "revision",
            "cancelled_at",
            "case_type_id",
            "priority_id",
            uses_cytology=coverage.workflow(),
            uses_gynecology=gynecology.workflow(),
            uses_consultation=Q(consultation__isnull=False),
            intraoperative_count=Subquery(entries.values("total")),
        )
        .first()
    )
    if row is None or (row["case_type__kind"] == CaseKind.CLINICAL and not clinical):
        return None
    clinician = " ".join(
        part
        for part in (row["ordering_clinician__given_names"], row["ordering_clinician__family_name"])
        if part
    )
    if clinician and row["ordering_clinician__credentials"]:
        clinician = f"{clinician}, {row['ordering_clinician__credentials']}"
    return CaseFacts(
        pk=row["pk"],
        number=row["number"],
        is_demonstration=row["is_demonstration"],
        status=row["status"],
        status_label=label_of(row["status"]),
        case_type=row["case_type__name"],
        case_kind=row["case_type__kind"],
        cytology_workflow=row["uses_cytology"],
        gynecology_workflow=row["uses_gynecology"],
        consultation_workflow=row["uses_consultation"],
        intraoperative_count=row["intraoperative_count"] or 0,
        patient_pk=row["patient_id"],
        patient_number=row["patient__number"],
        patient_is_demonstration=row["patient__is_demonstration"],
        sex=row["sex_label"] or "",
        age=age_range(row["age_range_upper_years"], row["age_estimated"]),
        client_pk=row["client_id"],
        client=row["client__name"],
        site=row["site__name"] or "",
        clinician_pk=row["ordering_clinician_id"],
        clinician=clinician,
        submitter_reference=row["submitter_reference"],
        priority=row["priority__name"],
        collected_on=row["collected_on"],
        collected_time=row["collected_time"],
        received_at=row["received_at"],
        received_by=_person(
            row["received_by__first_name"],
            row["received_by__last_name"],
            row["received_by__username"],
        ),
        received_via=ReceivedVia(row["received_via"]).label,
        clinical_history=row["clinical_history"],
        clinical_diagnosis=row["clinical_diagnosis"],
        requisition_codes=row["requisition_codes"],
        created_at=row["created_at"],
        created_by=_person(
            row["created_by__first_name"],
            row["created_by__last_name"],
            row["created_by__username"],
        ),
        revision=row["revision"],
        cancelled_at=row["cancelled_at"],
        case_type_pk=row["case_type_id"],
        priority_pk=row["priority_id"],
    )


@dataclass(frozen=True)
class PartRow:
    """A part as its case's page shows it."""

    pk: int
    designator: str
    label: str
    has_container_label: bool
    site_text: str
    laterality: str
    procedure: str
    fixative: str
    containers: int | None
    pieces: int | None
    removed_at: object
    fixed_at: object
    revision: int = 1
    # Of a clinical case's part only, which has no procedure or fixative.
    specimen_type: str = ""


def part_rows(user, case_id, records=False):
    """The parts of case `case_id`, in letter order (a cancelled case's only with `records`)."""
    from .models import Laterality

    rows = []
    specimen_types = None
    for row in (
        Part.objects.filter(case__in=_scope(user, records).filter(pk=case_id))
        .order_by("sequence")
        .values(
            "pk",
            "designator",
            "case__number",
            "case__case_type__kind",
            "site_text",
            "laterality",
            "procedure__name",
            "fixative__name",
            "containers",
            "pieces",
            "removed_at",
            "fixed_at",
            "revision",
            has_container_label=~Q(container_label=""),
        )
    ):
        if specimen_types is None:
            specimen_types = (
                dict(
                    ClinicalSpecimen.objects.filter(part__case_id=case_id).values_list(
                        "part_id", "specimen_type__name"
                    )
                )
                if row["case__case_type__kind"] == CaseKind.CLINICAL
                else {}
            )
        rows.append(
            PartRow(
                pk=row["pk"],
                designator=row["designator"],
                label=f"{row['case__number']}-{row['designator']}",
                has_container_label=row["has_container_label"],
                site_text=row["site_text"],
                laterality=Laterality(row["laterality"]).label if row["laterality"] else "",
                procedure=row["procedure__name"] or "",
                fixative=row["fixative__name"] or "",
                containers=row["containers"],
                pieces=row["pieces"],
                removed_at=row["removed_at"],
                fixed_at=row["fixed_at"],
                revision=row["revision"],
                specimen_type=specimen_types.get(row["pk"], ""),
            )
        )
    return rows
