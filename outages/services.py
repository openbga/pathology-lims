"""Entering the receipts of a paper log, matching each to its case, and closing the list.

Who: staff who accession cases enter, match and correct receipts; a supervisor confirms a
conflicting match, records a receipt without a case, and closes the list or opens it again
(outages.permissions). Each is checked before anything is locked and again on the account as the
change holds it. Order: the acting account and the receiver, then the outage FOR UPDATE, then the
receipt, then the case FOR SHARE, so a cancellation waits. One list's changes are made one after
the other: a number is entered once, and nothing is added while the list closes.

Each change writes the receipt, a PaperReceiptChange that keeps it as it then stood, and an audit
event in one transaction. A correction needs a reason. Accessioning a case from a receipt is
outages.accession, called by cases.services.accession_receipt.
"""

import datetime
import re
import unicodedata

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.acting import hold_actors
from accounts.models import User
from accounts.roles import ROLES, has_role
from cases.models import Case, case_label
from cases.selectors import case_records
from cases.services import RECEIVER_NOT_STAFF
from catalog.services import _expected_revision, _text, _whole, _writable
from core.audit import record_event
from jobs.locks import share_lock

from .models import (
    NUMBER_MAX,
    REASON_MAX,
    ChangeKind,
    Outage,
    Outcome,
    PaperReceipt,
    PaperReceiptChange,
)
from .permissions import require_reader, require_resolver
from .selectors import CONFLICT, ON_LOG, conflicts_of, evidence_of, others_of, with_conflicts

OUTAGE_MISSING = "Choose an outage from the list."
RECEIPT_MISSING = "Choose a paper receipt from the list."
CHANGED = "This record changed. Reload it and review it before saving again."
IS_CLOSED = "This list is closed. A supervisor can reopen it."
IS_OPEN = "This list is already open."
ENDS_AFTER = "Give a time after the paper log started."
FUTURE = "Give a time that has passed."
OUTSIDE_PERIOD = "Give a time within the paper log's period."
RECEIPTS_OUTSIDE = "Receipts on this list were received outside this period. Correct them first."
NUMBER_DIGIT = "Give the temporary number from the paper log. It has at least one digit."
NUMBER_TAKEN = "Another receipt on this list has this number."
NO_CHANGE = "Nothing changed."
NO_CASE = "No case found. Enter the full case number."
CASE_CANCELLED = (
    "Case {number} is cancelled. Enter the case that replaced it, or leave the receipt unmatched."
)
COUNTED_OUTSIDE = (
    "This receipt's time is outside the paper log's period. Correct one of them first."
)
SAME_CASE = "This receipt is already matched to that case."
ALREADY_UNMATCHED = "This receipt has no match to remove. Enter a case number."
NOT_CONFLICTING = "This match has no conflict to confirm."
UNRESOLVED_LEFT = "Resolve every unmatched and conflicting receipt first: {count} left."
TOTAL_DIFFERS = (
    "This list has {count} on the paper log and you counted {total}. Find the missing or extra "
    "receipt before closing."
)


class Repeated(ValidationError):
    """The number is on this list already: `receipt` is the earlier entry, left as it was."""

    def __init__(self, receipt):
        super().__init__({"number": "This number is already on the list. Nothing was saved."})
        self.receipt = receipt


def _held(actor, require):
    """The acting account's reading, held until the transaction ends."""
    return _held_with(actor, require, None)[0]


def _held_with(actor, require, receiver_id):
    """The acting account and, when one is named, the receiver, held until the transaction ends
    (as an accession holds them). Returns the acting account's reading and whether the receiver is
    an active laboratory account with a role."""
    require(actor)
    _writable()
    accounts = {actor.pk: actor}
    if receiver_id is not None and receiver_id not in accounts:
        receiver = User.objects.filter(pk=receiver_id).first()
        if receiver is not None:
            accounts[receiver_id] = receiver
    readings = {reading.pk: reading for reading in hold_actors(list(accounts.values()))}
    current = readings.get(actor.pk)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require(current)
    receiver = readings.get(receiver_id)
    return current, (
        receiver is not None and receiver.client_id is None and has_role(receiver, *ROLES)
    )


def _id(value, message):
    if not _whole(value) or not 0 < value < 2**63:
        raise ValidationError(message)
    return value


def _reason(value):
    value = _text("reason", value).strip()
    if not value:
        raise ValidationError({"reason": "A reason is required."})
    if len(value) > REASON_MAX:
        raise ValidationError({"reason": f"Keep the reason to {REASON_MAX:,} characters."})
    return value


def _minute(name, value):
    """An aware time to the minute, as a paper log gives it."""
    if not isinstance(value, datetime.datetime) or timezone.is_naive(value):
        raise ValidationError({name: "Enter a date and time."})
    return value.astimezone(datetime.UTC).replace(second=0, microsecond=0)


def _number(value):
    # One written number has one form: no invisible characters, é typed as one character or two,
    # and any dash.
    value = "".join(
        letter for letter in _text("number", value) if unicodedata.category(letter) != "Cf"
    )
    value = "".join(
        "-" if letter == "\u2212" or unicodedata.category(letter) == "Pd" else letter
        for letter in unicodedata.normalize("NFKC", value)
    )
    value = " ".join(value.split())
    if not re.search("[0-9]", value):
        raise ValidationError({"number": NUMBER_DIGIT})
    if len(value) > NUMBER_MAX:
        raise ValidationError({"number": f"Keep the number to {NUMBER_MAX} characters."})
    return value


def _period(started_at, ended_at):
    started_at, ended_at = _minute("started_at", started_at), _minute("ended_at", ended_at)
    if ended_at <= started_at:
        raise ValidationError({"ended_at": ENDS_AFTER})
    if ended_at > timezone.now():
        raise ValidationError({"ended_at": FUTURE})
    return started_at, ended_at


def _facts(outage):
    return {
        "started_at": outage.started_at.isoformat(),
        "ended_at": outage.ended_at.isoformat(),
        "paper_total": outage.paper_total,
        "closed": outage.closed_at is not None,
    }


def _receipt_facts(receipt):
    return {
        "outage": receipt.outage_id,
        "number": receipt.number,
        "received_by": receipt.received_by_id,
        "received_at": receipt.received_at.isoformat(),
        "outcome": str(receipt.outcome),
        "case": receipt.case_id,
        "shared_confirmed": receipt.shared_confirmed,
        "cancelled_confirmed": receipt.cancelled_confirmed,
    }


def _locked_outage(outage_id, expected_revision=None, *, closed=False):
    outage = Outage.objects.select_for_update().filter(pk=_id(outage_id, OUTAGE_MISSING)).first()
    if outage is None:
        raise ValidationError(OUTAGE_MISSING)
    if expected_revision is not None and outage.revision != _expected_revision(expected_revision):
        raise ValidationError(CHANGED)
    if closed and outage.closed_at is None:
        raise ValidationError(IS_OPEN)
    if not closed and outage.closed_at is not None:
        raise ValidationError(IS_CLOSED)
    return outage


def locked_receipt(receipt_id, expected_revision=None):
    """The receipt of an open list, its outage and itself held FOR UPDATE."""
    outage_id = (
        PaperReceipt.objects.filter(pk=_id(receipt_id, RECEIPT_MISSING))
        .values_list("outage_id", flat=True)
        .first()
    )
    if outage_id is None:
        raise ValidationError(RECEIPT_MISSING)
    outage = _locked_outage(outage_id)
    receipt = PaperReceipt.objects.select_for_update().get(pk=receipt_id)
    receipt.outage = outage
    if expected_revision is not None and receipt.revision != _expected_revision(expected_revision):
        raise ValidationError(CHANGED)
    return receipt


def _keep(actor, receipt, kind, reason=""):
    PaperReceiptChange.objects.create(
        receipt=receipt,
        sequence=receipt.revision,
        kind=kind,
        number=receipt.number,
        received_by_id=receipt.received_by_id,
        received_at=receipt.received_at,
        outcome=receipt.outcome,
        case_id=receipt.case_id,
        reason=reason,
        recorded_by=actor,
    )


def change(actor, receipt, kind, reason="", **values):
    """Write `values` to the held receipt with its kept change and audit event."""
    before = _receipt_facts(receipt)
    for name, value in values.items():
        setattr(receipt, name, value)
    receipt.revision += 1
    receipt.save(update_fields=[*values, "revision"])
    _keep(actor, receipt, kind, reason)
    record_event(
        actor=actor,
        action=f"paper_receipt.{kind}",
        obj=receipt,
        before=before,
        after=_receipt_facts(receipt),
        reason=reason,
    )
    return receipt


def matched_to(case_id):
    return {
        "outcome": Outcome.MATCHED,
        "case_id": case_id,
        "shared_confirmed": False,
        "cancelled_confirmed": False,
    }


def _without_case(outcome):
    return {**matched_to(None), "outcome": outcome}


def _held_case(current, number):
    """The id of the case `number` names, held FOR SHARE, refused once it is cancelled."""
    number = _text("case_number", number).strip().upper()
    case_id = (
        Case.objects.filter(pk__in=case_records(current), number=number)
        .values_list("pk", flat=True)
        .first()
    )
    if case_id is None:
        raise ValidationError({"case_number": NO_CASE})
    share_lock(Case, [case_id])
    # A fresh statement after the lock sees a cancellation just committed.
    if Case.objects.filter(pk=case_id, cancelled_at__isnull=False).exists():
        raise ValidationError({"case_number": CASE_CANCELLED.format(number=number)})
    return case_id


def _in_period(outage, received_at):
    return outage.started_at <= received_at <= outage.ended_at


def _check_received(outage, received_at):
    if not _in_period(outage, received_at):
        raise ValidationError({"received_at": OUTSIDE_PERIOD})


def _check_counted(receipt):
    """A receipt left out of the paper log is not held to its period; one that counts again is."""
    if not _in_period(receipt.outage, receipt.received_at):
        raise ValidationError(COUNTED_OUTSIDE)


@transaction.atomic
def open_outage(*, actor, started_at, ended_at):
    current = _held(actor, require_reader)
    started_at, ended_at = _period(started_at, ended_at)
    outage = Outage.objects.create(started_at=started_at, ended_at=ended_at, opened_by=current)
    record_event(actor=current, action="outage.opened", obj=outage, after=_facts(outage))
    return outage


@transaction.atomic
def correct_outage(*, actor, outage_id, expected_revision, started_at, ended_at, reason):
    current = _held(actor, require_reader)
    started_at, ended_at = _period(started_at, ended_at)
    reason = _reason(reason)
    outage = _locked_outage(outage_id, expected_revision)
    if (outage.started_at, outage.ended_at) == (started_at, ended_at):
        raise ValidationError(NO_CHANGE)
    receipts = PaperReceipt.objects.filter(ON_LOG, outage=outage)
    if receipts.exclude(received_at__range=(started_at, ended_at)).exists():
        raise ValidationError(RECEIPTS_OUTSIDE)
    before = _facts(outage)
    outage.started_at, outage.ended_at = started_at, ended_at
    return _save_outage(current, outage, "outage.corrected", before, reason)


def _save_outage(actor, outage, action, before, reason=""):
    outage.revision += 1
    outage.save()
    record_event(
        actor=actor,
        action=action,
        obj=outage,
        before=before,
        after=_facts(outage),
        reason=reason,
    )
    return outage


@transaction.atomic
def enter_receipt(*, actor, outage_id, number, received_by, received_at, case_number=""):
    """Enter one line of the paper log and, with `case_number`, match it to that case. A number
    already on the list raises Repeated with the earlier entry and saves nothing."""
    number, received_at = _number(number), _minute("received_at", received_at)
    received_by = _id(received_by, {"received_by": RECEIVER_NOT_STAFF})
    current, is_staff = _held_with(actor, require_reader, received_by)
    if not is_staff:
        raise ValidationError({"received_by": RECEIVER_NOT_STAFF})
    outage = _locked_outage(outage_id)
    earlier = PaperReceipt.objects.filter(outage=outage, number__iexact=number).first()
    if earlier is not None:
        raise Repeated(earlier)
    _check_received(outage, received_at)
    case_id = _held_case(current, case_number) if case_number else None
    receipt = PaperReceipt.objects.create(
        outage=outage,
        number=number,
        received_by_id=received_by,
        received_at=received_at,
        entered_by=current,
    )
    _keep(current, receipt, ChangeKind.ENTERED)
    record_event(
        actor=current, action="paper_receipt.entered", obj=receipt, after=_receipt_facts(receipt)
    )
    if case_id is not None:
        change(current, receipt, ChangeKind.MATCHED, **matched_to(case_id))
    return receipt


@transaction.atomic
def correct_receipt(
    *, actor, receipt_id, expected_revision, number, received_by, received_at, reason
):
    number, received_at = _number(number), _minute("received_at", received_at)
    received_by = _id(received_by, {"received_by": RECEIVER_NOT_STAFF})
    reason = _reason(reason)
    current, is_staff = _held_with(actor, require_reader, received_by)
    receipt = locked_receipt(receipt_id, expected_revision)
    # The person recorded may have left since: only a new receiver needs a role now.
    if received_by != receipt.received_by_id and not is_staff:
        raise ValidationError({"received_by": RECEIVER_NOT_STAFF})
    values = {"number": number, "received_by_id": received_by, "received_at": received_at}
    if all(getattr(receipt, name) == value for name, value in values.items()):
        raise ValidationError(NO_CHANGE)
    _check_received(receipt.outage, received_at)
    taken = PaperReceipt.objects.filter(outage=receipt.outage, number__iexact=number)
    if taken.exclude(pk=receipt.pk).exists():
        raise ValidationError({"number": NUMBER_TAKEN})
    return change(current, receipt, ChangeKind.DETAILS, reason, **values)


@transaction.atomic
def match_receipt(*, actor, receipt_id, expected_revision, case_number, reason=""):
    """Match the receipt to the case `case_number`, or leave it unmatched when that is blank. The
    first match needs no reason; replacing any earlier outcome does."""
    current = _held(actor, require_reader)
    receipt = locked_receipt(receipt_id, expected_revision)
    if receipt.outcome == Outcome.UNMATCHED:
        reason = ""
        if not case_number:
            raise ValidationError({"case_number": ALREADY_UNMATCHED})
    else:
        reason = _reason(reason)
        _check_counted(receipt)
    if not case_number:
        return change(
            current, receipt, ChangeKind.UNMATCHED, reason, **_without_case(Outcome.UNMATCHED)
        )
    case_id = _held_case(current, case_number)
    if case_id == receipt.case_id:
        raise ValidationError({"case_number": SAME_CASE})
    return change(current, receipt, ChangeKind.MATCHED, reason, **matched_to(case_id))


@transaction.atomic
def confirm_match(*, actor, receipt_id, expected_revision, conflicts, reason):
    """A supervisor keeps a conflicting match. `conflicts` is the evidence the person was shown
    (selectors.evidence_of): another receipt or a cancellation that appeared since is refused, not
    confirmed unseen."""
    current = _held(actor, require_resolver)
    reason = _reason(reason)
    receipt = locked_receipt(receipt_id, expected_revision)
    share_lock(Case, [receipt.case_id])
    found = conflicts_of(
        with_conflicts(PaperReceipt.objects.filter(pk=receipt.pk)).select_related("case").get()
    )
    if not found:
        raise ValidationError(NOT_CONFLICTING)
    if sorted(evidence_of(found, others_of(receipt))) != sorted(conflicts):
        raise ValidationError(CHANGED)
    values = {f"{name}_confirmed": True for name in found}
    return change(current, receipt, ChangeKind.CONFIRMED, reason, **values)


@transaction.atomic
def record_without_case(*, actor, receipt_id, expected_revision, on_log, reason):
    """A supervisor records that the receipt has no case: `on_log` when it is on the paper log and
    none is needed, otherwise it was entered by mistake and does not count."""
    current = _held(actor, require_resolver)
    reason = _reason(reason)
    if not isinstance(on_log, bool):
        raise ValidationError({"on_log": "Choose why there is no case."})
    receipt = locked_receipt(receipt_id, expected_revision)
    outcome = Outcome.NO_CASE if on_log else Outcome.NOT_ON_LOG
    if receipt.outcome == outcome:
        raise ValidationError(NO_CHANGE)
    if on_log:
        _check_counted(receipt)
    return change(current, receipt, ChangeKind(outcome.value), reason, **_without_case(outcome))


@transaction.atomic
def close_outage(*, actor, outage_id, expected_revision, paper_total):
    """Close the list once every receipt is resolved and as many are on it as on the paper log."""
    current = _held(actor, require_resolver)
    if not _whole(paper_total) or not 0 <= paper_total < 2**31:
        raise ValidationError({"paper_total": "Enter a whole number."})
    outage = _locked_outage(outage_id, expected_revision)
    receipts = PaperReceipt.objects.filter(outage=outage)
    left = receipts.filter(outcome=Outcome.UNMATCHED).count()
    left += with_conflicts(receipts).filter(CONFLICT).count()
    if left:
        raise ValidationError(UNRESOLVED_LEFT.format(count=left))
    count = receipts.filter(ON_LOG).count()
    if count != paper_total:
        noun = "receipt" if count == 1 else "receipts"
        raise ValidationError(
            {"paper_total": TOTAL_DIFFERS.format(count=f"{count} {noun}", total=paper_total)}
        )
    before = _facts(outage)
    outage.paper_total, outage.closed_by, outage.closed_at = paper_total, current, timezone.now()
    return _save_outage(current, outage, "outage.closed", before)


@transaction.atomic
def reopen_outage(*, actor, outage_id, expected_revision, reason):
    current = _held(actor, require_resolver)
    reason = _reason(reason)
    outage = _locked_outage(outage_id, expected_revision, closed=True)
    before = _facts(outage)
    outage.paper_total = outage.closed_by = outage.closed_at = None
    return _save_outage(current, outage, "outage.reopened", before, reason)


def match_label(receipt):
    """ "matched to case S26-000123", or what else became of it, for a message."""
    if receipt.case_id is None:
        return Outcome(receipt.outcome).label.lower()
    return f"matched to case {case_label(receipt.case.number, receipt.case.is_demonstration)}"
