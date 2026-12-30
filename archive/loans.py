"""Loans and retrievals: a request to retrieve blocks or slides of one case, the loan that answers
it, and each item scanned out on it and back in.

Who: archive.permissions.FILE_ROLES, checked before anything is locked and again on the account as
the change holds it (archive.services._held_filer). Order: the account, then the loan (FOR
UPDATE), then the block or slide (custody.material.one_item, through
archive.services.available_item), then its open loan item. Each change records an attributed audit
event in its own transaction: ids, dates and the return's condition. The requester, the borrower,
the purpose and the written authorization may name people: they stay on the loan and out of audit
details. A cancellation reason and a return note are recorded as written; their help asks staff to
leave patient names and identifiers out.

A request can be made for any case that is not cancelled. Recording the loan adds the borrower, the
written authorization and the date due back. Items are then scanned out, each an available block
or slide of the loan's case once it is signed out (available_item) that no outstanding order for
further work needs (further_work.status.needed), and scanned back in with their condition. A
request is cancelled with a reason until something has been sent.
"""

import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from cases.days import laboratory_date
from cases.models import Case
from cases.selectors import readable_cases
from catalog.models import CaseKind
from catalog.services import _expected_revision, _text
from core.audit import record_event
from further_work.status import needed, outstanding
from stations.identifiers import resolve
from stations.models import Kind

from .models import PARTY_MAX, REASON_MAX, Condition, Loan, LoanItem
from .services import UNKNOWN, _held_filer, _id, _reason, _refused, available_item

REQUESTED = "archive.loan_requested"
AUTHORIZED = "archive.loan_authorized"
CANCELLED = "archive.loan_cancelled"
SENT = "archive.loan_item_sent"
RETURNED = "archive.loan_item_returned"

LOAN_MISSING = "Choose a loan from the list."
LOAN_CHANGED = "This loan changed. Reload it and review it before saving again."
NO_CASE = "No case found. Enter the full case number."
NO_TISSUE = "Case {number} is a clinical case: it has no blocks or slides."
CASE_CANCELLED = "Case {number} is cancelled: no material is requested from it."
ALREADY_AUTHORIZED = "This loan is already recorded."
IS_CANCELLED = "This request is cancelled."
NOT_AUTHORIZED = "Record the loan's borrower, authorization and return date first."
ITEMS_SENT = "Items have been sent out on this loan. Record their return instead."
OTHER_CASE = "{identifier} is not of case {number}, the case this loan is for."
NOT_SIGNED = (
    "{identifier} is on a case that is not signed out. Send it once the case is signed out."
)
NEEDED = "{identifier} is needed for {order}. Send it once that order is completed or cancelled."
NOT_OUT = "{identifier} is not out on this loan."
NOTE_NEEDED = "Describe the condition."
RETURN_BEFORE_REQUEST = "Give a date on or after the day of the request."


def _party(name, value):
    value = _text(name, value).strip()
    if not value:
        raise ValidationError({name: "This field is required."})
    if len(value) > PARTY_MAX:
        raise ValidationError({name: f"Keep it to {PARTY_MAX} characters."})
    return value


def _narrative(name, value, *, required=True):
    value = _text(name, value).strip()
    if required and not value:
        raise ValidationError({name: "This field is required."})
    if len(value) > REASON_MAX:
        raise ValidationError({name: f"Keep it to {REASON_MAX:,} characters."})
    return value


def _date(name, value):
    if not isinstance(value, datetime.date) or isinstance(value, datetime.datetime):
        raise ValidationError({name: "Enter a date."})
    return value


def _locked(loan_id, expected_revision=None):
    loan = Loan.objects.select_for_update().filter(pk=_id(loan_id, LOAN_MISSING)).first()
    if loan is None:
        raise ValidationError(LOAN_MISSING)
    if expected_revision is not None and loan.revision != expected_revision:
        raise ValidationError(LOAN_CHANGED)
    return loan


def _facts(loan):
    return {
        "case": loan.case_id,
        "needed_by": loan.needed_by.isoformat(),
        "due_on": loan.due_on.isoformat() if loan.due_on else None,
        "authorized": loan.authorized_at is not None,
        "cancelled": loan.cancelled_at is not None,
    }


def _item_facts(row):
    return {
        "loan": row.loan_id,
        "block": row.block_id,
        "slide": row.slide_id,
        "condition": row.condition or None,
    }


@sensitive_variables("requester", "purpose", "case_number")
@transaction.atomic
def request_loan(*, actor, case_number, requester, purpose, needed_by):
    """Record a request to retrieve blocks or slides of the case numbered `case_number`."""
    current = _held_filer(actor)
    case_number = _text("case_number", case_number).strip().upper()
    found = resolve(current, case_number)
    if found is None or found.kind != Kind.CASE:
        raise ValidationError({"case_number": NO_CASE})
    case = Case.objects.filter(pk__in=readable_cases(current), pk=found.case_id).first()
    if case is None:
        raise ValidationError({"case_number": CASE_CANCELLED.format(number=found.identifier)})
    if case.case_type.kind == CaseKind.CLINICAL:
        raise ValidationError({"case_number": NO_TISSUE.format(number=case.number)})
    loan = Loan.objects.create(
        case=case,
        requested_at=timezone.now(),
        requester=_party("requester", requester),
        purpose=_narrative("purpose", purpose),
        needed_by=_date("needed_by", needed_by),
        requested_by=current,
    )
    record_event(actor=current, action=REQUESTED, obj=loan, after=_facts(loan))
    return loan


@sensitive_variables("borrower", "authorization")
@transaction.atomic
def authorize_loan(*, actor, loan_id, expected_revision, borrower, authorization, due_on):
    """Record the loan's borrower, its written authorization and the date it is due back."""
    current = _held_filer(actor)
    expected_revision = _expected_revision(expected_revision)
    borrower = _party("borrower", borrower)
    authorization = _narrative("authorization", authorization)
    due_on = _date("due_on", due_on)
    loan = _locked(loan_id, expected_revision)
    if loan.cancelled_at is not None:
        raise ValidationError(IS_CANCELLED)
    if loan.authorized_at is not None:
        raise ValidationError(ALREADY_AUTHORIZED)
    case = Case.objects.values_list("number", "cancelled_at").get(pk=loan.case_id)
    if case[1] is not None:
        raise ValidationError(CASE_CANCELLED.format(number=case[0]))
    now = timezone.now()
    if due_on < laboratory_date(loan.requested_at):
        raise ValidationError({"due_on": RETURN_BEFORE_REQUEST})
    before = _facts(loan)
    loan.borrower, loan.authorization, loan.due_on = borrower, authorization, due_on
    loan.authorized_by, loan.authorized_at = current, max(now, loan.requested_at)
    loan.revision += 1
    loan.save(
        update_fields=[
            "borrower",
            "authorization",
            "due_on",
            "authorized_by",
            "authorized_at",
            "revision",
        ]
    )
    record_event(actor=current, action=AUTHORIZED, obj=loan, before=before, after=_facts(loan))
    return loan


@transaction.atomic
def cancel_loan(*, actor, loan_id, expected_revision, reason):
    """Cancel a request, or a recorded loan with nothing sent, with a reason."""
    current = _held_filer(actor)
    expected_revision = _expected_revision(expected_revision)
    reason = _reason(reason)
    loan = _locked(loan_id, expected_revision)
    if loan.cancelled_at is not None:
        raise ValidationError(IS_CANCELLED)
    if LoanItem.objects.filter(loan=loan).exists():
        raise ValidationError(ITEMS_SENT)
    before = _facts(loan)
    loan.cancelled_by, loan.cancelled_at = current, max(timezone.now(), loan.requested_at)
    loan.cancel_reason = reason
    loan.revision += 1
    loan.save(update_fields=["cancelled_by", "cancelled_at", "cancel_reason", "revision"])
    record_event(
        actor=current, action=CANCELLED, obj=loan, before=before, after=_facts(loan), reason=reason
    )
    return loan


def _open_loan(loan_id):
    loan = _locked(loan_id)
    if loan.cancelled_at is not None:
        raise ValidationError(IS_CANCELLED)
    if loan.authorized_at is None:
        raise ValidationError(NOT_AUTHORIZED)
    return loan


@sensitive_variables("identifier")
@transaction.atomic
def send_item(*, actor, loan_id, identifier):
    """Scan the block or slide whose full identifier was given out on loan `loan_id`."""
    current = _held_filer(actor)
    identifier = _text("identifier", identifier).strip()
    loan = _open_loan(loan_id)
    found = resolve(current, identifier)
    if found is not None and found.case_id != loan.case_id:
        number = Case.objects.values_list("number", flat=True).get(pk=loan.case_id)
        raise _refused(identifier, OTHER_CASE.replace("{number}", number))
    item, _case = available_item(current, identifier, not_signed=NOT_SIGNED)
    # An order holds the item it needs FOR SHARE until it is saved, so it is seen here.
    ids = {Kind.BLOCK: [], Kind.SLIDE: [], item.kind: [item.pk]}
    order = needed(outstanding(), ids[Kind.BLOCK], ids[Kind.SLIDE]).get((item.kind, item.pk))
    if order is not None:
        raise _refused(identifier, NEEDED.replace("{order}", order))
    row = LoanItem.objects.create(
        loan=loan,
        sent_by=current,
        sent_at=max(timezone.now(), loan.authorized_at),
        **{f"{item.kind}_id": item.pk},
    )
    record_event(actor=current, action=SENT, obj=row, after=_item_facts(row))
    return row


@sensitive_variables("identifier", "note")
@transaction.atomic
def return_item(*, actor, loan_id, identifier, condition, note=""):
    """Record the block or slide scanned back in from loan `loan_id`, with its condition. A note
    is required unless it came back as sent."""
    current = _held_filer(actor)
    identifier = _text("identifier", identifier).strip()
    if condition not in Condition.values:
        raise ValidationError({"condition": "Choose the condition."})
    note = _narrative("note", note, required=False)
    if condition != Condition.AS_SENT and not note:
        raise ValidationError({"note": NOTE_NEEDED})
    loan = _locked(loan_id)
    found = resolve(current, identifier)
    if found is None:
        raise ValidationError({"identifier": UNKNOWN})
    row = (
        LoanItem.objects.select_for_update()
        .filter(loan=loan, returned_at__isnull=True, **{f"{found.kind}_id": found.pk})
        .first()
        if found.kind in (Kind.BLOCK, Kind.SLIDE)
        else None
    )
    if row is None:
        raise _refused(identifier, NOT_OUT)
    before = _item_facts(row)
    row.returned_by, row.returned_at = current, max(timezone.now(), row.sent_at)
    row.condition, row.return_note = condition, note
    row.save(update_fields=["returned_by", "returned_at", "condition", "return_note"])
    record_event(
        actor=current, action=RETURNED, obj=row, before=before, after=_item_facts(row), reason=note
    )
    return row


__all__ = ["authorize_loan", "cancel_loan", "request_loan", "return_item", "send_item"]
