"""Append evidence of actual human contact. These actions send nothing."""

from datetime import UTC, datetime

from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from cases.permissions import require_accessioner
from cases.services import lock_case_parts
from clients.models import Client, ClientContact, ClientSite
from core.audit import record_event
from core.signoffs import name_of
from jobs.locks import share_lock
from requisitions.selectors import available_contacts

from . import delivery
from .contact_selectors import STALE, amended_versions, check_seen, contact_review
from .models import DELIVERY_REASON_LIMIT, AmendmentContact, ContactMethod, ReportVersion
from .rules import checked_text
from .stage import SIGNED_OUT

RECORDED = "report.amendment_contact_recorded"
CORRECTED = "report.amendment_contact_corrected"
VOIDED = "report.amendment_contact_voided"


def _actual_time(value, first_issue, now):
    """The client can have been told of the error before the correction was signed."""
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise ValidationError({"occurred_at": "Give a date and time."})
    try:
        actual = value.astimezone(UTC)
    except ValueError, OverflowError:
        raise ValidationError({"occurred_at": "Give a valid date and time."}) from None
    if not first_issue <= actual <= now:
        raise ValidationError({"occurred_at": "Choose a time from original sign-out through now."})
    return actual


def _locked_review(current, number, recipient_id, supersedes_id, void):
    if not isinstance(number, str):
        raise ValidationError(STALE, code="changed")
    try:
        case_id, client_id, site_id = (
            amended_versions(current)
            .values_list("report__case_id", "report__case__client_id", "report__case__site_id")
            .get(number=number)
        )
        share_lock(Client, [client_id])
        share_lock(ClientSite, [site_id])
        if not void:
            share_lock(ClientContact, [delivery._id(recipient_id, "recipient_id")])
        case, _ = lock_case_parts(
            actor=current, case_id=case_id, part_ids=[], open_only=False, clinical=True
        )
        require_accessioner(current)
        if case.status != SIGNED_OUT:
            raise ValidationError(STALE, code="changed")
        return contact_review(current, number, supersedes_id, void=void)
    except ObjectDoesNotExist:
        raise ValidationError(STALE, code="changed") from None


@sensitive_variables()
def _append(
    *,
    actor,
    number,
    seen,
    supersedes_id,
    reason,
    void,
    sender_id=None,
    recipient_id=None,
    method="",
    occurred_at=None,
):
    # The same account gates as manual delivery. The case lock serializes all
    # contacts with one another and with further issues, including a replacement.
    with delivery._actors(actor, sender_id) as (current, sender):
        review = _locked_review(current, number, recipient_id, supersedes_id, void)
        check_seen(seen, review.seen)
        version = review.version
        prior = review.prior
        if prior:
            reason = checked_text(reason, "reason", DELIVERY_REASON_LIMIT)
        elif reason != "":
            raise ValidationError({"reason": "Give a reason only for a correction or void."})
        now = delivery._now()
        if now < version["signed_at"] or (
            review.last_recorded_at and now < review.last_recorded_at
        ):
            raise ValidationError(
                "The clock is earlier than the amendment or last contact entry. Try again later.",
                code="clock",
            )
        fields = {}
        if not void:
            delivery._id(sender_id, "sender_id")
            if not isinstance(method, str) or method not in ContactMethod.values:
                raise ValidationError({"method": "Choose how the client was told."})
            recipient = (
                available_contacts(current, version["case_id"]).filter(pk=recipient_id).first()
            )
            if recipient is None:
                raise ValidationError(
                    {"recipient_id": "Choose an active contact for this organization and site."}
                )
            actual = _actual_time(occurred_at, version["first_signed_at"], now)
            if prior and (
                prior["sender_id"],
                prior["recipient_id"],
                prior["method"],
                prior["occurred_at"],
            ) == (sender.pk, recipient.pk, method, actual):
                raise ValidationError("Change a contact detail before recording a correction.")
            fields = {
                "sender": sender,
                "sender_name": name_of(sender),
                "recipient": recipient,
                "recipient_name": recipient.name,
                "recipient_revision": recipient.revision,
                "method": method,
                "occurred_at": actual,
            }
        entry = AmendmentContact.objects.create(
            version_id=version["pk"],
            sequence=review.next_sequence,
            supersedes_id=supersedes_id,
            reason=reason,
            voided=void,
            recorded_by=current,
            recorded_by_name=name_of(current),
            recorded_at=now,
            **fields,
        )
        # The version ties the change to the original patient. Names, contact
        # details and the reason stay in the private history.
        record_event(
            actor=current,
            action=VOIDED if void else CORRECTED if prior else RECORDED,
            obj=ReportVersion(pk=entry.version_id),
            after={"entry": entry.pk, "supersedes": supersedes_id},
        )
        return entry


@sensitive_variables()
@transaction.atomic
def record_contact(
    *,
    actor,
    number,
    sender_id,
    recipient_id,
    method,
    occurred_at,
    seen,
    supersedes_id=None,
    reason="",
):
    """Record another contact or replace one effective entry with a reason."""
    return _append(
        actor=actor,
        number=number,
        sender_id=sender_id,
        recipient_id=recipient_id,
        method=method,
        occurred_at=occurred_at,
        seen=seen,
        supersedes_id=supersedes_id,
        reason=reason,
        void=False,
    )


@sensitive_variables()
@transaction.atomic
def void_contact(*, actor, number, supersedes_id, reason, seen):
    """Void one erroneous contact, retaining it and all earlier corrections."""
    return _append(
        actor=actor, number=number, supersedes_id=supersedes_id, reason=reason, seen=seen, void=True
    )
