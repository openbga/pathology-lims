"""Reads of cases for pages, files and the items built on them.

Who may read a case is decided here once: `readable_cases(user)`, every staff role, no client
portal account (the portal shows reports, a later item). The case pages, the list, and the files of
a case (attachments.owners, registered in cases.apps) all start from it.

What pages get is a projection, never a Case: a case names its patient, and a template given the
case could reach the patient's marked fields through it. CaseFacts and PartRow hold what every
staff role sees: the case's details, the patient's number and whether it is a demonstration
record, and the sex and age the case copied. None of these reads records anything: the page that
shows a case notes it (core.access).

For a caller in another app:

- readable_cases(user) -> a composable queryset of permitted case ids. Portal and role-less
  accounts receive PermissionDenied.
- case_facts(user, case_id) -> CaseFacts or None; part_rows(user, case_id) -> rows in letter order;
- cases.status.with_status(queryset) / status_of(user, case): the status worked out from the parts;
- cases.services documents the lock order a change to a case or its parts takes.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.db.models import Count, F, Q

from accounts.roles import require_staff
from core.patient_information import may_view
from patients.ages import Age, age_range

from .models import Case, Part
from .status import label_of, with_status


def readable_cases(user):
    """Primary keys of cases this active laboratory staff member may open."""
    if getattr(user, "client_id", None) is not None:
        raise PermissionDenied("Cases are read by laboratory staff.")
    require_staff(user)
    return Case.objects.values_list("pk", flat=True)


def case_references(user):
    """Number and demonstration mark for a link or an attachment breadcrumb."""
    return readable_cases(user).values_list("pk", "number", "is_demonstration", named=True)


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
    "reference": F("submitter_reference"),
}


AGE_COLUMNS = {"age_value", "age_unit", "age_range_upper_years", "age_estimated"}


def _age_columns(user):
    if may_view(user):
        return ("age_value", "age_unit", "age_estimated")
    return ("age_range_upper_years", "age_estimated")


def list_rows(user):
    """Projected list rows with the permitted age precision, status and part count."""
    return (
        with_status(readable_cases(user))
        .annotate(part_count=Count("parts"))
        .values(
            "status",
            "part_count",
            "sex_label",
            *_age_columns(user),
            **ROW_COLUMNS,
        )
    )


def _displayed_age(row):
    if "age_range_upper_years" in row:
        return age_range(row["age_range_upper_years"], row["age_estimated"])
    if row["age_value"] is None:
        return ""
    return str(Age(row["age_value"], row["age_unit"], row["age_estimated"]))


def present_rows(rows):
    presented = []
    for row in rows:
        shown = {key: value for key, value in row.items() if key not in AGE_COLUMNS}
        shown["age"] = _displayed_age(row)
        shown["status_label"] = label_of(row["status"])
        presented.append(shown)
    return presented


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


def _person(first, last, username):
    return " ".join(part for part in (first, last) if part) or (username or "")


def case_facts(user, case_id):
    """The facts of case `case_id` (CaseFacts), or None. Reads no marked field of the patient."""
    from .models import ReceivedVia

    row = (
        with_status(readable_cases(user).filter(pk=case_id))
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
            *_age_columns(user),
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
        )
        .first()
    )
    if row is None:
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
        patient_pk=row["patient_id"],
        patient_number=row["patient__number"],
        patient_is_demonstration=row["patient__is_demonstration"],
        sex=row["sex_label"] or "",
        age=_displayed_age(row),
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
    containers: int
    pieces: int | None
    removed_at: object
    fixed_at: object


def part_rows(user, case_id):
    """The parts of case `case_id`, in letter order."""
    from .models import Laterality

    rows = []
    for row in (
        Part.objects.filter(case__in=readable_cases(user).filter(pk=case_id))
        .order_by("sequence")
        .values(
            "pk",
            "designator",
            "case__number",
            "site_text",
            "laterality",
            "procedure__name",
            "fixative__name",
            "containers",
            "pieces",
            "removed_at",
            "fixed_at",
            has_container_label=~Q(container_label=""),
        )
    ):
        rows.append(
            PartRow(
                pk=row["pk"],
                designator=row["designator"],
                label=f"{row['case__number']}-{row['designator']}",
                has_container_label=row["has_container_label"],
                site_text=row["site_text"],
                laterality=Laterality(row["laterality"]).label if row["laterality"] else "",
                procedure=row["procedure__name"],
                fixative=row["fixative__name"],
                containers=row["containers"],
                pieces=row["pieces"],
                removed_at=row["removed_at"],
                fixed_at=row["fixed_at"],
            )
        )
    return rows
