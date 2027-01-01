"""Report recipients, manual delivery work and the evidence a staff page carries.

Routing scopes are for clients and jobs to combine with their own grant checks. Staff
pages use a fresh account and one_reading. They get projections, never a case, account
or version with its content.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, F, OuterRef, Prefetch
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.models import User
from cases.models import Case
from cases.permissions import require_accessioner
from cases.selectors import case_records, open_cases, readable_cases
from clients.models import ClinicianAffiliation
from core.concurrency import one_reading
from core.signoffs import name_of

from . import copies
from .models import (
    MANUAL_METHODS,
    CopyRecipient,
    DeliveryMethod,
    ManualDelivery,
    ReportDestination,
    ReportVersion,
)

STALE = "This page is out of date. Check the current recipients and delivery records."
ALREADY_SELECTED = "This clinician already receives a copy by this method at this destination."


def open_portal_copies():
    """Open case paths only. The caller must still apply organization and site grants."""
    return copies.selected().filter(
        copies.live(),
        method=DeliveryMethod.PORTAL,
        case__cancelled_at__isnull=True,
        case__report__isnull=True,
    )


def signed_portal_copies():
    """After issue the version's scope is frozen. A withdrawal ends only its own path."""
    return ReportDestination.objects.filter(
        method=DeliveryMethod.PORTAL,
        recipient__withdrawal__isnull=True,
        version__report__case__cancelled_at__isnull=True,
        version__report__case_id=F("recipient__case_id"),
        version__report__case__patient_id=F("recipient__patient_id"),
    )


def portal_pairs(version_id):
    """Additional organization/site pairs for a signed version's report-ready notices."""
    return set(
        signed_portal_copies().filter(version_id=version_id).values_list("client_id", "site_id")
    )


def _keeper(user):
    require_accessioner(user)
    if not User.objects.filter(pk=user.pk, is_active=True, client_id=None).exists():
        raise PermissionDenied


def active_affiliations(user):
    _keeper(user)
    return copies.with_names(copies.available(), "revision").order_by(
        "clinician__family_name", "clinician__given_names", "client__name", "site__name", "pk"
    )


def delivery_versions(user):
    """The signed versions whose delivery this reader follows: cases they may open."""
    _keeper(user)
    return ReportVersion.objects.filter(report__case__in=readable_cases(user))


def pending_versions(user):
    """One row while any manual destination has no current, unvoided delivery."""
    completed = ManualDelivery.objects.filter(
        destination_id=OuterRef("pk"), replacement__isnull=True, voided=False
    )
    waiting = ReportDestination.objects.filter(
        version_id=OuterRef("pk"), method__in=MANUAL_METHODS
    ).exclude(Exists(completed))
    return (
        delivery_versions(user)
        .filter(Exists(waiting))
        .defer("content_sha256")
        .order_by("signed_at", "pk")
    )


def _id(pk, model):
    if type(pk) is not int or not 1 <= pk <= 2**63 - 1:
        raise model.DoesNotExist
    return pk


@sensitive_variables()
def _token(action, *values):
    return salted_hmac(
        f"reports.delivery.{action}", json.dumps(values, sort_keys=True), algorithm="sha256"
    ).hexdigest()


def check_seen(seen, expected):
    if (
        not isinstance(seen, str)
        or len(seen) != 64
        or not seen.isascii()
        or not constant_time_compare(seen, expected)
    ):
        raise ValidationError(STALE, code="changed")


def _case_state(user, case_id, *, open_only):
    _keeper(user)
    scope = open_cases(user) if open_only else readable_cases(user)
    return scope.values(
        "pk",
        "revision",
        "patient_id",
        "patient__revision",
        "report__pk",
        "client__revision",
        "site__revision",
        "ordering_clinician__revision",
    ).get(pk=_id(case_id, Case))


@one_reading()
@sensitive_variables()
def chooser_seen(user, case_id):
    """Bind the first choice to this reader and the case and patient as opened."""
    return _token("choose", user.pk, _case_state(user, case_id, open_only=True))


@dataclass(frozen=True)
class CopyReview:
    party: copies.Party
    seen: str


@one_reading()
@sensitive_variables()
def copy_review(user, case_id, affiliation_id, method):
    """Bind confirmation to the exact active affiliation, method and case as reviewed."""
    case = _case_state(user, case_id, open_only=True)
    if not isinstance(method, str) or method not in DeliveryMethod.values:
        raise ValidationError({"method": "Choose a delivery method."})
    links = copies.with_names(
        copies.available(), "revision", "client__revision", "site__revision", "clinician__revision"
    )
    link = links.get(pk=_id(affiliation_id, ClinicianAffiliation))
    if copies.selected().filter(case_id=case_id, affiliation=link, method=method).exists():
        raise ValidationError(ALREADY_SELECTED, code="duplicate")
    party = copies.current_party(link, method)
    seen = _token(
        "add",
        user.pk,
        case,
        copies.revisions(case_id),
        vars(party),
        link.pk,
        link.revision,
        link.client.revision,
        link.site.revision if link.site_id else None,
        link.clinician.revision,
    )
    return CopyReview(party, seen)


@one_reading()
@sensitive_variables()
def withdrawal_review(user, case_id, recipient_id):
    case = _case_state(user, case_id, open_only=False)
    row = copies.selected().get(case_id=case_id, pk=_id(recipient_id, CopyRecipient))
    last_destination = None
    if case["report__pk"] is not None:
        if row.method != DeliveryMethod.PORTAL:
            raise CopyRecipient.DoesNotExist
        row = row.destinations.order_by("-version__sequence").first()
        if row is None:
            raise CopyRecipient.DoesNotExist
        last_destination = row.pk
    # Confirm withdrawal against every issue the operator could see when reviewing.
    seen = _token(
        "withdraw", user.pk, case, copies.revisions(case_id), recipient_id, last_destination
    )
    return CopyReview(copies.frozen_party(row), seen)


@dataclass(frozen=True)
class CopyFacts:
    pk: int
    affiliation_id: int
    party: copies.Party
    valid: bool
    added_by: str
    added_at: datetime
    withdrawn_by: str
    withdrawn_at: datetime | None
    reason: str
    can_withdraw: bool


@one_reading()
@sensitive_variables()
def copy_recipients(user, case_id):
    """The designation as selected, including any subsequent withdrawal."""
    _keeper(user)
    signed = case_records(user).values_list("report__pk", flat=True).get(pk=_id(case_id, Case))
    rows = (
        CopyRecipient.objects.filter(case_id=case_id)
        .select_related("added_by", "withdrawal__withdrawn_by")
        .only(
            "affiliation_id",
            *copies.PARTY_FIELDS,
            "client_name",
            "site_name",
            "clinician_name",
            "method",
            "added_at",
            "added_by__username",
            "added_by__first_name",
            "added_by__last_name",
            "withdrawal__reason",
            "withdrawal__withdrawn_at",
            "withdrawal__withdrawn_by__username",
            "withdrawal__withdrawn_by__first_name",
            "withdrawal__withdrawn_by__last_name",
        )
        .annotate(valid=copies.live())
        .order_by("pk")
    )
    facts = []
    for row in rows:
        end = getattr(row, "withdrawal", None)
        facts.append(
            CopyFacts(
                row.pk,
                row.affiliation_id,
                copies.frozen_party(row),
                bool(row.valid),
                name_of(row.added_by),
                row.added_at,
                name_of(end.withdrawn_by) if end else "",
                end.withdrawn_at if end else None,
                end.reason if end else "",
                end is None and (signed is None or row.method == DeliveryMethod.PORTAL),
            )
        )
    return tuple(facts)


@dataclass(frozen=True)
class DeliveryFacts:
    pk: int
    sender_id: int | None
    sender_name: str
    sender_roles: str
    sent_at: datetime | None
    recorded_by_id: int
    recorded_by_name: str
    recorded_by_roles: str
    recorded_at: datetime
    endpoint: str
    voided: bool
    reason: str
    supersedes_id: int | None


@dataclass(frozen=True)
class DestinationFacts:
    pk: int
    recipient_id: int
    party: copies.Party
    withdrawn: bool
    valid: bool
    history: tuple[DeliveryFacts, ...]

    @property
    def latest(self):
        return self.history[-1] if self.history else None

    @property
    def pending(self):
        return self.party.method in MANUAL_METHODS and (self.latest is None or self.latest.voided)


def _destinations(version_id):
    return (
        ReportDestination.objects.filter(version_id=version_id)
        .annotate(
            withdrawn=F("recipient__withdrawal__pk"),
            valid=Exists(CopyRecipient.objects.filter(copies.live(), pk=OuterRef("recipient_id"))),
        )
        .prefetch_related(
            Prefetch(
                "deliveries", queryset=ManualDelivery.objects.order_by("pk"), to_attr="entries"
            )
        )
        .order_by("pk")
    )


@sensitive_variables()
def _facts(row):
    history = tuple(
        DeliveryFacts(
            entry.pk,
            entry.sender_id,
            entry.sender_name,
            entry.sender_roles,
            entry.sent_at,
            entry.recorded_by_id,
            entry.recorded_by_name,
            entry.recorded_by_roles,
            entry.recorded_at,
            entry.endpoint,
            entry.voided,
            entry.reason,
            entry.supersedes_id,
        )
        for entry in row.entries
    )
    return DestinationFacts(
        row.pk,
        row.recipient_id,
        copies.frozen_party(row),
        row.withdrawn is not None,
        row.valid,
        history,
    )


@one_reading()
@sensitive_variables()
def delivery_destinations(user, version_id):
    version = (
        delivery_versions(user).values_list("pk", flat=True).get(pk=_id(version_id, ReportVersion))
    )
    return tuple(_facts(row) for row in _destinations(version))


@dataclass(frozen=True)
class ManualReview:
    destination: DestinationFacts
    signed_at: datetime
    seen: str


@one_reading()
@sensitive_variables()
def manual_review(user, version_id, destination_id):
    case_id, signed_at = (
        delivery_versions(user)
        .values_list("report__case_id", "signed_at")
        .get(pk=_id(version_id, ReportVersion))
    )
    row = _destinations(version_id).get(
        pk=_id(destination_id, ReportDestination), method__in=MANUAL_METHODS
    )
    destination = _facts(row)
    seen = _token(
        "manual",
        user.pk,
        _case_state(user, case_id, open_only=False),
        version_id,
        destination.pk,
        copies.revisions(case_id),
        destination.latest.pk if destination.latest else None,
    )
    return ManualReview(destination, signed_at, seen)
