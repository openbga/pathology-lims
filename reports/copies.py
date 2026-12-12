"""Directory facts shared by copy selection, preview and release.

Call after deciding who can see the case. The case lock serializes every change of
designation. The directory rows must be held earlier in the case lock order.
"""

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db.models import Exists, F, OuterRef, Q
from django.views.decorators.debug import sensitive_variables

from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation
from jobs.locks import share_lock

from .models import CopyRecipient, DeliveryMethod, ReportDestination

INVALID_COPY = (
    "A copy recipient is no longer available. Ask accessioning staff to withdraw the "
    "selection and check who should receive the copy before signing."
)
PARTY_FIELDS = ("client_id", "site_id", "clinician_id")


def available():
    """An exact affiliation, including an active site of that organization when specified."""
    return ClinicianAffiliation.objects.filter(
        Q(site_id__isnull=True) | Q(site__client_id=F("client_id"), site__is_active=True),
        is_active=True,
        client__is_active=True,
        clinician__is_active=True,
    )


def selected():
    return CopyRecipient.objects.filter(withdrawal__isnull=True)


def live():
    """A designation cannot follow a move or an affiliation ended and restored."""
    return Q(
        Q(site_id__isnull=True, affiliation__site_id__isnull=True)
        | Q(
            site_id=F("affiliation__site_id"),
            site__client_id=F("client_id"),
            site__is_active=True,
        ),
        affiliation__is_active=True,
        affiliation__revision=F("affiliation_revision"),
        affiliation__client_id=F("client_id"),
        affiliation__clinician_id=F("clinician_id"),
        clinician__is_active=True,
        client__is_active=True,
        case__patient_id=F("patient_id"),
    )


def references(case_id):
    """Directory keys to lock. Keep the recipient keys to detect a replacement."""
    return tuple(
        selected()
        .filter(case_id=case_id)
        .order_by("pk")
        .values_list("pk", *PARTY_FIELDS, "affiliation_id")
    )


def revisions(case_id):
    """Every addition and withdrawal, and directory changes for the remaining copies."""
    rows = (
        CopyRecipient.objects.filter(case_id=case_id)
        .order_by("pk")
        .values_list(
            "pk",
            "withdrawal__pk",
            "client__revision",
            "site__revision",
            "clinician__revision",
            "affiliation__revision",
        )
    )
    return [row if row[1] is None else row[:2] for row in rows]


def hold_directory(ordering, copies, choice=None):
    """One ordered lock per kind across the order, all active copies and any choice."""
    parties = [(*ordering, None), *(row[1:] for row in copies)]
    if choice is not None:
        parties.append(choice)
    for index, model in enumerate((Client, ClientSite, Clinician, ClinicianAffiliation)):
        share_lock(model, [row[index] for row in parties])


def with_names(rows, *fields):
    """Current names for selection and preview. Never load unrelated contact details."""
    return rows.select_related("client", "site", "clinician").only(
        *fields,
        *PARTY_FIELDS,
        "client__name",
        "site__name",
        "clinician__given_names",
        "clinician__family_name",
        "clinician__credentials",
    )


@dataclass(frozen=True)
class Party:
    client_id: int
    site_id: int | None
    clinician_id: int
    client_name: str
    site_name: str
    clinician_name: str
    method: str

    @property
    def method_label(self):
        return DeliveryMethod(self.method).label


def current_party(row, method):
    return Party(
        row.client_id,
        row.site_id,
        row.clinician_id,
        row.client.name,
        row.site.name if row.site_id else "",
        row.clinician.display_name,
        method,
    )


def frozen_party(row):
    return Party(
        row.client_id,
        row.site_id,
        row.clinician_id,
        row.client_name,
        row.site_name,
        row.clinician_name,
        row.method,
    )


@dataclass(frozen=True)
class Selection:
    recipient_id: int
    party: Party
    valid: bool


@sensitive_variables()
def for_signing(case_id):
    rows = (
        with_names(selected().filter(case_id=case_id), "method")
        .annotate(valid=live())
        .order_by("pk")
    )
    return tuple(Selection(row.pk, current_party(row, row.method), bool(row.valid)) for row in rows)


@sensitive_variables()
def for_addendum(report_id):
    """Reuse each unwithdrawn R1 instruction, even when the directory has changed.

    A directory warning still belongs on the review. It cannot move an issued copy
    to a new address or prevent a supplement to the findings from being signed.
    """
    rows = (
        ReportDestination.objects.filter(
            version__report_id=report_id,
            version__sequence=1,
            recipient__withdrawal__isnull=True,
        )
        .annotate(valid=Exists(CopyRecipient.objects.filter(live(), pk=OuterRef("recipient_id"))))
        .order_by("recipient_id")
    )
    return tuple(Selection(row.recipient_id, frozen_party(row), row.valid) for row in rows)


def check_selections(selections):
    if any(not row.valid for row in selections):
        raise ValidationError(INVALID_COPY, code="invalid_copy")


@sensitive_variables()
def freeze(version, selections):
    """The release's parties, as seen under the directory and case locks."""
    return ReportDestination.objects.bulk_create(
        ReportDestination(version=version, recipient_id=row.recipient_id, **vars(row.party))
        for row in selections
    )
