"""Authorized additions, withdrawals and manual report delivery.

Follow the case work lock order. The case serializes selection with sign-out, moves
and cancellations, and keeps a withdrawal behind any report notice already sending.
A delivery is an observation by a member of staff. It sends nothing.
"""

from contextlib import contextmanager
from datetime import UTC, datetime

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Max
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import ROLES, has_role
from cases.models import Case
from cases.permissions import require_accessioner
from cases.selectors import readable_cases
from cases.services import CANCELLED, ISOLATION, lock_case_parts
from cases.status import CANCELLED as CANCELLED_STAGE
from clients.models import ClinicianAffiliation
from core.audit import record_event
from core.concurrency import at_read_committed
from core.signoffs import name_of, roles_label

from . import content, copies
from .delivery_selectors import STALE, check_seen, copy_review, manual_review, withdrawal_review
from .models import (
    DELIVERY_REASON_LIMIT,
    ENDPOINT_LIMIT,
    CopyRecipient,
    CopyWithdrawal,
    DeliveryMethod,
    ManualDelivery,
    ReportVersion,
)


def _id(value, name):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: "Choose a record from the list."})
    return value


@sensitive_variables()
def _text(value, name, limit):
    if not isinstance(value, str) or "\x00" in value:
        raise ValidationError({name: "Enter text."})
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError({name: "Enter valid text."}) from None
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value:
        raise ValidationError({name: "This field is required."})
    if len(value) > limit:
        raise ValidationError({name: f"Use at most {limit} characters."})
    return value


def _reason(value):
    return _text(value, "reason", DELIVERY_REASON_LIMIT)


def _now():
    # The same clock as sign-out, read after the locks.
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        return cursor.fetchone()[0]


@contextmanager
def _actors(actor, sender_id=None):
    require_accessioner(actor)
    if not at_read_committed():
        raise ValidationError(ISOLATION)
    accounts = [actor]
    if sender_id is not None and _id(sender_id, "sender_id") != actor.pk:
        accounts.append(User(pk=sender_id))
    held = {account.pk: account for account in hold_actors(accounts)}
    current = held.get(actor.pk)
    if current is None:
        raise PermissionDenied
    require_accessioner(current)
    sender = current if sender_id is None else held.get(sender_id)
    if sender is None or not has_role(sender, *ROLES):
        raise ValidationError({"sender_id": "Choose an active laboratory staff member."})
    with scope(held.values()):
        try:
            yield current, sender
        except ObjectDoesNotExist:
            raise ValidationError(STALE, code="changed") from None


def _lock(current, case_id, *, choice=None, open_only=False):
    case_id = _id(case_id, "case_id")
    held = content.hold_copy_sources(case_id, choice)
    case, _ = lock_case_parts(actor=current, case_id=case_id, open_only=open_only, part_ids=[])
    if case.status == CANCELLED_STAGE:
        raise ValidationError(CANCELLED, code="cancelled")
    if held != content.copy_sources(case_id):
        raise ValidationError(STALE, code="changed")
    require_accessioner(current)
    return held[0][0]  # patient id


@sensitive_variables()
@transaction.atomic
def add_copy(*, actor, case_id, affiliation_id, method, seen, confirm_portal=False):
    """Confirm exactly the case and destination shown, including the effect of Portal."""
    with _actors(actor) as (current, _):
        choice = ClinicianAffiliation.objects.values_list(*copies.PARTY_FIELDS, "pk").get(
            pk=_id(affiliation_id, "affiliation_id")
        )
        patient_id = _lock(current, case_id, choice=choice, open_only=True)
        review = copy_review(current, case_id, affiliation_id, method)
        check_seen(seen, review.seen)
        if method == DeliveryMethod.PORTAL and confirm_portal is not True:
            raise ValidationError(
                {"confirm_portal": "Confirm that this organization may see the case in the portal."}
            )
        revision = ClinicianAffiliation.objects.values_list("revision", flat=True).get(
            pk=affiliation_id, client_id=choice[0], site_id=choice[1], clinician_id=choice[2]
        )
        row = CopyRecipient.objects.create(
            case_id=case_id,
            patient_id=patient_id,
            affiliation_id=affiliation_id,
            affiliation_revision=revision,
            added_by=current,
            added_at=_now(),
            **vars(review.party),
        )
        record_event(
            actor=current,
            action="case.copy_added",
            obj=Case(pk=case_id),
            after={"recipient": row.pk, "affiliation": affiliation_id, "method": row.method},
        )
        return row


@sensitive_variables()
def _withdraw(actor, row, at, reason):
    # A clock set back can tie the selection. The withdrawal takes effect at commit,
    # without changing the time of a move or cancellation that caused it.
    end = CopyWithdrawal.objects.create(
        recipient=row, withdrawn_by=actor, withdrawn_at=max(at, row.added_at), reason=reason
    )
    record_event(
        actor=actor,
        action="case.copy_withdrawn",
        obj=Case(pk=row.case_id),
        after={"recipient": row.pk, "withdrawal": end.pk},
        reason=reason,
    )
    return end


@sensitive_variables()
@transaction.atomic
def withdraw_copy(*, actor, case_id, recipient_id, seen, reason):
    """After issue a Portal path can still be withdrawn. No signed record changes."""
    with _actors(actor) as (current, _):
        _lock(current, case_id)
        review = withdrawal_review(current, case_id, recipient_id)
        check_seen(seen, review.seen)
        # Sign-out can tie a draft ahead of the clock. Under the case lock, include
        # the latest signature in the history the withdrawal must follow.
        row = (
            copies.selected()
            .only("case_id", "added_at")
            .annotate(last_signed_at=Max("case__report__versions__signed_at"))
            .get(case_id=case_id, pk=recipient_id)
        )
        at = _now()
        if row.last_signed_at is not None:
            at = max(at, row.last_signed_at)
        return _withdraw(current, row, at, _reason(reason))


def end_for_case(*, actor, case_id):
    """cases.corrections.when_case_left hook, called with the account and case held."""
    require_accessioner(actor)
    if not at_read_committed():
        raise ValidationError(ISOLATION)
    recipients = list(
        copies.selected().filter(case_id=case_id).only("case_id", "added_at").order_by("pk")
    )
    if not recipients:
        return None

    def finish(at):
        cancelled = Case.objects.filter(pk=case_id, cancelled_at__isnull=False).exists()
        reason = "Case cancelled." if cancelled else "Case moved to another patient."
        for row in recipients:
            _withdraw(actor, row, at, reason)

    return finish


def _sent_at(value, signed_at, now):
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise ValidationError({"sent_at": "Give a date and time."})
    try:
        value = value.astimezone(UTC)
    except ValueError, OverflowError:
        raise ValidationError({"sent_at": "Give a valid date and time."}) from None
    if not signed_at <= value <= now:
        raise ValidationError({"sent_at": "Choose a time from sign-out through now."})
    return value


@sensitive_variables()
def _record(
    *,
    actor,
    version_id,
    destination_id,
    seen,
    supersedes_id,
    reason,
    voided,
    sent_at=None,
    endpoint="",
    confirm_endpoint=False,
    sender_id=None,
):
    with _actors(actor, sender_id) as (current, sender):
        version = ReportVersion.objects.filter(report__case__in=readable_cases(current))
        case_id = version.values_list("report__case_id", flat=True).get(
            pk=_id(version_id, "version_id")
        )
        _lock(current, case_id)
        review = manual_review(current, version_id, destination_id)
        check_seen(seen, review.seen)
        latest = review.destination.latest
        if supersedes_id is not None:
            _id(supersedes_id, "supersedes_id")
        if supersedes_id != (latest.pk if latest else None):
            raise ValidationError(STALE, code="changed")
        if latest:
            reason = _reason(reason)
        elif reason != "":
            raise ValidationError({"reason": "Give a reason only when correcting a delivery."})
        now = _now()
        if now < review.signed_at or (latest and now < latest.recorded_at):
            raise ValidationError(
                "The clock is earlier than sign-out or the last delivery entry. "
                "Try again when the clock catches up."
            )
        if voided:
            if not latest or latest.voided:
                raise ValidationError("Choose a recorded delivery to void.")
            sender = None
        else:
            if confirm_endpoint is not True:
                raise ValidationError({"confirm_endpoint": "Confirm the delivery destination."})
            endpoint = _text(endpoint, "endpoint", ENDPOINT_LIMIT)
            sent_at = _sent_at(sent_at, review.signed_at, now)
            if latest and (latest.sent_at, latest.endpoint, latest.sender_id) == (
                sent_at,
                endpoint,
                sender.pk,
            ):
                raise ValidationError("Change a delivery detail before saving the correction.")
        entry = ManualDelivery.objects.create(
            destination_id=destination_id,
            supersedes_id=supersedes_id,
            reason=reason,
            voided=voided,
            sent_at=sent_at,
            endpoint=endpoint,
            sender=sender,
            sender_name=name_of(sender) if sender else "",
            sender_roles=roles_label(sender) if sender else "",
            recorded_by=current,
            recorded_by_name=name_of(current),
            recorded_by_roles=roles_label(current),
            recorded_at=now,
        )
        action = "report.delivery_corrected" if latest else "report.delivery_recorded"
        record_event(
            actor=current,
            action="report.delivery_voided" if voided else action,
            obj=ReportVersion(pk=version_id),
            after={
                "destination": destination_id,
                "delivery": entry.pk,
                "supersedes": supersedes_id,
                "sender": entry.sender_id,
                "sent_at": content.iso_instant(sent_at) if sent_at else None,
            },
            reason=reason,
        )
        return entry


@sensitive_variables()
@transaction.atomic
def record_delivery(
    *,
    actor,
    version_id,
    destination_id,
    seen,
    sent_at,
    endpoint,
    confirm_endpoint,
    sender_id=None,
    supersedes_id=None,
    reason="",
):
    """Record what was delivered, or supersede the latest observation with a reason."""
    return _record(
        actor=actor,
        version_id=version_id,
        destination_id=destination_id,
        seen=seen,
        sent_at=sent_at,
        endpoint=endpoint,
        confirm_endpoint=confirm_endpoint,
        sender_id=sender_id,
        supersedes_id=supersedes_id,
        reason=reason,
        voided=False,
    )


@sensitive_variables()
@transaction.atomic
def void_delivery(*, actor, version_id, destination_id, seen, supersedes_id, reason):
    """Keep the recorded delivery, mark it void and put the destination back on the list."""
    return _record(
        actor=actor,
        version_id=version_id,
        destination_id=destination_id,
        seen=seen,
        supersedes_id=supersedes_id,
        reason=reason,
        voided=True,
    )
