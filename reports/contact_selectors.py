"""Private staff history of telling the ordering client about a signed correction."""

import json
from dataclasses import dataclass
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, F, OuterRef, Subquery
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.models import User
from cases.permissions import require_accessioner
from cases.selectors import readable_cases
from core.concurrency import one_reading
from requisitions.selectors import available_contacts

from .models import AmendmentContact, ContactMethod, ReportVersion, VersionKind

STALE = "This page is out of date. Check the amendment and its current contacts before recording."


def amended_versions(user):
    """One row per signed amendment, even if subsequently replaced.

    A recipient of a copy, its delivery, a notice or a portal read says nothing
    about who at the ordering client was actually told about this error.
    """
    require_accessioner(user)
    if not User.objects.filter(pk=user.pk, is_active=True, client_id=None).exists():
        raise PermissionDenied
    effective = AmendmentContact.objects.filter(
        version_id=OuterRef("pk"), replacement__isnull=True, voided=False
    )
    return (
        ReportVersion.objects.filter(
            report__case_id__in=readable_cases(user), kind=VersionKind.AMENDMENT
        )
        .defer("content_sha256")
        .annotate(client_told=Exists(effective))
    )


def _version(user, number):
    if not isinstance(number, str):
        raise ReportVersion.DoesNotExist
    issues = ReportVersion.objects.filter(report_id=OuterRef("report_id"))
    return (
        amended_versions(user)
        .values(
            "pk",
            "number",
            "signed_at",
            "client_told",
            replaces_number=F("replaces__number"),
            replacement_number=F("replaced_by__number"),
            first_signed_at=Subquery(issues.filter(sequence=1).values("signed_at")),
            latest_id=Subquery(issues.order_by("-sequence").values("pk")[:1]),
            case_id=F("report__case_id"),
            case_number=F("report__case__number"),
            patient_id=F("report__case__patient_id"),
            demonstration=F("report__case__is_demonstration"),
            client_id=F("report__case__client_id"),
            client_name=F("report__case__client__name"),
            client_revision=F("report__case__client__revision"),
            site_name=F("report__case__site__name"),
            site_revision=F("report__case__site__revision"),
        )
        .get(number=number)
    )


def _entries(version):
    """Only display facts from the recording itself. Never follow a live name."""
    return (
        AmendmentContact.objects.filter(version_id=version["pk"])
        .values(
            "pk",
            "sequence",
            "sender_id",
            "sender_name",
            "recipient_id",
            "recipient_name",
            "occurred_at",
            "method",
            "recorded_by_name",
            "recorded_at",
            "reason",
            "voided",
            prior_sequence=F("supersedes__sequence"),
            replaced_by=F("replacement__sequence"),
        )
        .order_by("sequence")
    )


@one_reading()
@sensitive_variables()
def contact_history(user, number):
    version = _version(user, number)
    history = list(_entries(version))
    for entry in history:
        if not entry["voided"]:
            entry["method_label"] = ContactMethod(entry["method"]).label
    return version, history


@dataclass(frozen=True, repr=False)
class ContactReview:
    version: dict
    prior: dict | None
    next_sequence: int
    last_recorded_at: datetime | None
    has_recipients: bool
    seen: str


@one_reading()
@sensitive_variables()
def contact_review(user, number, supersedes_id=None, *, void=False):
    """Bind each action to its exact issue, contact history and eligible recipients."""
    version = _version(user, number)
    prior = None
    if supersedes_id is not None:
        if type(supersedes_id) is not int or not 1 <= supersedes_id <= 2**63 - 1:
            raise AmendmentContact.DoesNotExist
        prior = _entries(version).get(pk=supersedes_id, voided=False, replacement__isnull=True)
        prior["method_label"] = ContactMethod(prior["method"]).label
    elif void:
        raise AmendmentContact.DoesNotExist
    last = (
        AmendmentContact.objects.filter(version_id=version["pk"])
        .order_by("-sequence")
        .values("sequence", "recorded_at")
        .first()
    )
    sequence = last["sequence"] + 1 if last else 1
    # Voiding requires no live participant. In particular it stays possible after
    # the contact leaves the organization or the sender's account is deactivated.
    recipients = []
    if not void:
        recipients = list(
            available_contacts(user, version["case_id"])
            .order_by("pk")
            .values_list("pk", "revision")
        )
    state = (
        user.pk,
        version["pk"],
        version["latest_id"],
        version["case_id"],
        version["patient_id"],
        version["client_revision"],
        version["site_revision"],
        sequence,
        supersedes_id,
        void,
        recipients,
    )
    seen = salted_hmac(
        "reports.amendment_contact", json.dumps(state), algorithm="sha256"
    ).hexdigest()
    return ContactReview(
        version, prior, sequence, last["recorded_at"] if last else None, bool(recipients), seen
    )


def check_seen(seen, expected):
    if (
        not isinstance(seen, str)
        or len(seen) != 64
        or not seen.isascii()
        or not constant_time_compare(seen, expected)
    ):
        raise ValidationError(STALE, code="changed")
