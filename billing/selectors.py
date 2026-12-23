"""Reads of a case's bill-to and coverage details: the case page's panel and the details page's
history. Neither reads a marked value (billing.models.MARKED): the panel says whether details
exist, and billing staff also see the bill-to party and the payers."""

from dataclasses import dataclass

from django.db.models import F, OuterRef

from cases.selectors import case_records
from core.models import AuditEvent
from core.signoffs import name_of

from .models import BillingDetails
from .permissions import can_bill, can_read_charges

DETAILS_TYPE = BillingDetails._meta.label_lower
ACTIONS = {
    "billingdetails.recorded": "Details recorded",
    "billingdetails.changed": "Details changed",
}


@dataclass(frozen=True)
class Panel:
    case_id: int
    recorded: bool
    changed_at: object
    changed_by: str
    # Billing staff only: what the details say, without patient information.
    biller: bool
    bill_to: str
    payer: str
    secondary_payer: str
    can_change: bool
    # Billing staff and the charge rules' keepers: the case's charge lines (Totals), else None.
    charges: object = None


def with_bill_to():
    """On Case (OuterRef("pk")): its details when they name a bill-to party. A case without one
    is on Billing's dashboard and in the case list's Bill-to party: None."""
    return BillingDetails.objects.filter(case_id=OuterRef("pk")).exclude(bill_to="")


def case_panel(user, facts):
    """The Bill-to and coverage panel of the case's page, drawn in its one reading: every staff
    role that opens the case sees whether details exist (case_records checks the reader)."""
    if not case_records(user).filter(pk=facts.pk).exists():
        return None
    details = (
        BillingDetails.objects.filter(case_id=facts.pk)
        .select_related("changed_by")
        .only(
            "bill_to",
            "bill_to_other",
            "payer",
            "secondary_payer",
            "changed_at",
            "changed_by__username",
            "changed_by__first_name",
            "changed_by__last_name",
        )
        .first()
    )
    biller = can_bill(user)
    reads_charges = can_read_charges(user)
    return Panel(
        case_id=facts.pk,
        recorded=details is not None,
        changed_at=details.changed_at if details else None,
        changed_by=name_of(details.changed_by) if details else "",
        biller=biller,
        bill_to=details.bill_to_label if details and biller else "",
        payer=details.payer if details and biller else "",
        secondary_payer=details.secondary_payer if details and biller else "",
        can_change=biller and facts.cancelled_at is None,
        charges=charge_totals(facts.pk) if reads_charges else None,
    )


def _label(name):
    label = str(BillingDetails._meta.get_field(name).verbose_name)
    if name.startswith("secondary_"):
        return f"Secondary {label[0].lower()}{label[1:]}"
    return label


def history(details):
    """The details' changes, oldest first: what happened, who, when and the reason. The marked
    values never reached the events (core.audit)."""
    if details is None:
        return ()
    events = (
        AuditEvent.objects.filter(object_type=DETAILS_TYPE, object_id=str(details.pk))
        .select_related("actor")
        .order_by("occurred_at", "id")
    )
    return tuple(
        {
            "title": ACTIONS.get(event.action, event.action),
            "at": event.occurred_at,
            "actor": event.actor,
            "reason": event.reason,
            "detail": (
                ("Recorded: " if event.action == "billingdetails.recorded" else "Changed: ")
                + ", ".join(_label(n) for n in changed)
                if changed
                else ""
            ),
        }
        for event in events
        for changed in [(event.after or {}).get("changed") or []]
    )


# --- Charge lines -------------------------------------------------------------------------------


def charge_lines(reader):
    """The charge lines of the cases `reader` may open (cases.selectors.case_records), for the
    Charge lines list and Billing's dashboard; the reader's role is checked by the caller."""
    from .models import ChargeLine

    return ChargeLine.objects.filter(case_id__in=case_records(reader))


def with_charge():
    """On Case (OuterRef("pk")): its lines that are not voided."""
    from .models import ChargeLine

    return ChargeLine.objects.filter(case_id=OuterRef("pk"), voided_at__isnull=True)


def signed_cutoff(now, turnaround=None):
    """The moment before which a case signed out without a charge line is late: the start of the
    laboratory's working day before today (cases.turnaround), or of yesterday while the working
    week is not set. With a Monday-to-Friday week, a case signed out on Thursday is late from
    Saturday (Friday is the working day before it), and one signed out on Friday is late from
    Tuesday (Monday is)."""
    import datetime

    from cases import turnaround as lab_days
    from cases.days import day_start, laboratory_date

    calendar = turnaround if turnaround is not None else lab_days.load()
    today = laboratory_date(now)
    if calendar.weekdays:
        day = calendar.before(today, 1)
    else:
        day = today - datetime.timedelta(days=1)
    return day_start(day)


def signed_before(cutoff):
    """On Case: its original report was signed before `cutoff`."""
    from django.db.models import Exists

    from reports.models import ReportVersion, VersionKind

    return Exists(
        ReportVersion.objects.filter(
            report__case_id=OuterRef("pk"), kind=VersionKind.ORIGINAL, signed_at__lt=cutoff
        )
    )


def first_signed():
    """On Case: when its original report was signed."""
    from django.db.models import Subquery

    from reports.models import ReportVersion, VersionKind

    return Subquery(
        ReportVersion.objects.filter(
            report__case_id=OuterRef("pk"), kind=VersionKind.ORIGINAL
        ).values("signed_at")[:1]
    )


@dataclass(frozen=True)
class Totals:
    lines: int
    to_review: int
    ready: int


def charge_totals(case_id):
    """How many lines the case has, and how many are to review and ready: the case page's panel."""
    from django.db.models import Count

    from .models import STATE_CONDITIONS, ChargeLine, LineState

    counts = ChargeLine.objects.filter(case_id=case_id).aggregate(
        lines=Count("pk", filter=~STATE_CONDITIONS[LineState.VOIDED]),
        to_review=Count("pk", filter=STATE_CONDITIONS[LineState.TO_REVIEW]),
        ready=Count("pk", filter=STATE_CONDITIONS[LineState.READY]),
    )
    return Totals(**counts)


# The export file's columns, in order: the line, the case, the patient and the coverage.
EXPORT_COLUMNS = (
    ("export", "Export"),
    ("line", "Line"),
    ("case_number", "Case number"),
    ("case_type", "Case type"),
    ("item", "Item"),
    ("service_date", "Service date"),
    ("code", "Code"),
    ("description", "Description"),
    ("units", "Units"),
    ("component", "Component"),
    ("client_account", "Client account number"),
    ("client", "Client organization"),
    ("ordering_clinician", "Ordering clinician"),
    ("patient_number", "Patient number"),
    ("family_name", "Family name"),
    ("given_names", "Given names"),
    ("birth_date", "Date of birth"),
    ("birth_date_estimated", "Date of birth estimated"),
    ("sex", "Sex"),
    ("address_line1", "Street address"),
    ("address_line2", "Apartment, building or PO box"),
    ("city", "City or town"),
    ("region", "State, province or region"),
    ("postal_code", "Postal code"),
    ("country", "Country"),
    ("bill_to", "Bill to"),
    ("payer", "Payer"),
    ("member_number", "Member number"),
    ("group_number", "Group number"),
    ("subscriber_name", "Subscriber"),
    ("subscriber_relationship", "Subscriber's relationship to the patient"),
    ("effective_from", "Effective from"),
    ("effective_to", "Effective to"),
    ("secondary_payer", "Secondary payer"),
    ("secondary_member_number", "Secondary member number"),
    ("secondary_group_number", "Secondary group number"),
    ("secondary_subscriber_name", "Secondary subscriber"),
    ("secondary_subscriber_relationship", "Secondary subscriber's relationship to the patient"),
    ("secondary_effective_from", "Secondary effective from"),
    ("secondary_effective_to", "Secondary effective to"),
    ("authorization_reference", "Authorization reference"),
)
# The only patient columns the file's query reads, by the export column each fills.
PATIENT_COLUMNS = {
    "patient_number": F("case__patient__number"),
    "family_name": F("case__patient__family_name"),
    "given_names": F("case__patient__given_names"),
    "birth_date": F("case__patient__birth_date"),
    "birth_date_estimated": F("case__patient__birth_date_estimated"),
    "address_line1": F("case__patient__address_line1"),
    "address_line2": F("case__patient__address_line2"),
    "city": F("case__patient__city"),
    "region": F("case__patient__region"),
    "postal_code": F("case__patient__postal_code"),
    "country": F("case__patient__country"),
}
COVERAGE_COLUMNS = (
    "payer",
    "member_number",
    "group_number",
    "subscriber_name",
    "subscriber_relationship",
    "effective_from",
    "effective_to",
    "secondary_payer",
    "secondary_member_number",
    "secondary_group_number",
    "secondary_subscriber_name",
    "secondary_subscriber_relationship",
    "secondary_effective_from",
    "secondary_effective_to",
    "authorization_reference",
)


def _text(value):
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def export_rows(export):
    """The export's file as rows of text, a heading row first: each line with its case, the
    patient's details and the case's bill-to and coverage details as they are when the file is
    read. Only for an account the view has checked (billing.permissions.require_exporter); the
    view notes the read of each case. Returns (rows, cases): cases as (case id, patient id)."""
    from .models import ChargeLine

    lines = (
        ChargeLine.objects.filter(export=export)
        .select_related(
            "case__case_type",
            "case__client",
            "case__ordering_clinician",
            "case__billing_details",
        )
        .annotate(**PATIENT_COLUMNS)
        .order_by("case__case_type__prefix", "case__year", "case__sequence", "service_date", "pk")
    )
    rows = [[label for _, label in EXPORT_COLUMNS]]
    cases = {}
    for line in lines:
        case = line.case
        details = getattr(case, "billing_details", None)
        cases[case.pk] = case.patient_id
        clinician = case.ordering_clinician
        values = {
            "export": export.pk,
            "line": line.pk,
            "case_number": case.number,
            "case_type": case.case_type.name,
            "item": line.item,
            "service_date": line.service_date,
            "code": line.code,
            "description": line.description,
            "units": line.units,
            "component": line.component,
            "client_account": case.client.account_number,
            "client": case.client.name,
            "ordering_clinician": clinician.display_name if clinician else "",
            **{name: getattr(line, name) for name in PATIENT_COLUMNS},
            "birth_date_estimated": "yes" if line.birth_date_estimated else "no",
            "sex": case.sex_label,
            "bill_to": details.bill_to_label if details else "",
            **{name: getattr(details, name) if details else "" for name in COVERAGE_COLUMNS},
        }
        rows.append([_text(values[name]) for name, _ in EXPORT_COLUMNS])
    return rows, cases
