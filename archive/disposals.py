"""Disposal of blocks and slides past their retain-until date: authorizing a batch with its method,
recording who carried it out and on which day, and cancelling a batch not yet carried out.

Who: a staff account holding Can authorize disposal authorizes and cancels a batch
(archive.permissions.require_disposal_authorizer); archive.permissions.FILE_ROLES record that it
was carried out. Each is checked before anything is locked and again on the account as the change
holds it. Order: the account, then the disposal (FOR UPDATE), then the cases (FOR SHARE, so a
retention hold placed meanwhile waits: retention.services locks the case to place one), then their
blocks and slides (FOR UPDATE, in id order, as filing and loans lock an item), then the items' open
filings. What is due is worked out after those locks (archive.due). Each change records an
attributed audit event in its own transaction: ids, dates and the method, never patient
information.

Authorizing takes every item of the chosen cases that is due and refuses a case with nothing due
or with an item recorded at a location outside the laboratory. Recording the disposal checks each
item again on the day it was disposed of: one now held, on loan, out, or not past its date refuses
the record, and the batch is cancelled and authorized again without it. Once recorded, each item's
open filing ends, it shows as disposed of, and filing and loans refuse it (archive.services.
available_item). The items' records stay.
"""

import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.acting import hold_actor
from cases.days import laboratory_date
from cases.models import Case
from catalog.services import _expected_revision, _text, _whole, _writable
from core.audit import record_event
from custody import events
from custody.models import LocationKind
from histology.models import Block, Slide
from jobs.locks import share_lock
from stations.models import Kind

from .due import due_cases
from .models import METHOD_MAX, Disposal, DisposalItem, Filing
from .permissions import require_disposal_authorizer
from .services import _held_filer, _id, _reason

AUTHORIZED = "archive.disposal_authorized"
RECORDED = "archive.disposal_recorded"
CANCELLED = "archive.disposal_cancelled"

# The most cases one batch takes.
MAX_CASES = 100

DISPOSAL_MISSING = "Choose a disposal from the list."
DISPOSAL_CHANGED = "This disposal changed. Reload it and review it before saving again."
NO_CASES = "Choose at least one case."
TOO_MANY = f"Choose at most {MAX_CASES} cases for one disposal."
NOTHING_DUE = "Nothing is due for disposal now on {numbers}. Reload the list."
OUTSIDE = (
    "{identifier} is recorded at a location outside the laboratory. Record its return first, "
    "or leave case {number} out."
)
IS_CANCELLED = "This disposal is cancelled."
IS_RECORDED = "This disposal is already recorded as carried out."
NOT_DUE = (
    "No longer due for disposal: {identifiers}. Cancel this disposal and authorize the rest again."
)
STILL_OUTSIDE = (
    "Recorded at a location outside the laboratory: {identifiers}. Record the return, or cancel "
    "this disposal and authorize the rest again."
)
FUTURE = "Give today's date or an earlier one."
BEFORE_AUTHORIZED = "Give a date on or after the day the disposal was authorized."
REMOVAL_REASON = "Disposed of: disposal {disposal}"


def _held_authorizer(actor):
    """The acting account held until the transaction ends, its grant checked again on that
    reading: a grant taken away while the change waited refuses the change."""
    require_disposal_authorizer(actor)
    _writable()
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_disposal_authorizer(current)
    return current


def _method(value):
    value = _text("method", value).strip()
    if not value:
        raise ValidationError({"method": "Give the method of disposal."})
    if len(value) > METHOD_MAX:
        raise ValidationError({"method": f"Keep the method to {METHOD_MAX} characters."})
    return value


def _case_ids(values):
    if not isinstance(values, list | tuple) or not values:
        raise ValidationError({"cases": NO_CASES})
    if not all(_whole(value) and 0 < value < 2**63 for value in values):
        raise ValidationError({"cases": NO_CASES})
    ids = sorted(set(values))
    if len(ids) > MAX_CASES:
        raise ValidationError({"cases": TOO_MANY})
    return ids


def _lock_material(case_ids):
    """Hold the cases (FOR SHARE) and their blocks and slides (FOR UPDATE, in id order)."""
    share_lock(Case, case_ids)
    list(
        Block.objects.select_for_update(of=("self",))
        .filter(part__case_id__in=case_ids)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    list(
        Slide.objects.select_for_update(of=("self",))
        .filter(part__case_id__in=case_ids)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _outside(case_id, item):
    return events.position(case_id, item.kind, item.pk).kind == LocationKind.EXTERNAL


def _facts(disposal, items=None):
    facts = {
        "method": disposal.method,
        "disposed_on": disposal.disposed_on.isoformat() if disposal.disposed_on else None,
        "cancelled": disposal.cancelled_at is not None,
    }
    if items is not None:
        facts["blocks"] = sorted(item.block_id for item in items if item.block_id)
        facts["slides"] = sorted(item.slide_id for item in items if item.slide_id)
    return facts


@transaction.atomic
def authorize_disposal(*, actor, case_ids, method):
    """Authorize the disposal of every block and slide due on the cases `case_ids`, by `method`."""
    current = _held_authorizer(actor)
    method = _method(method)
    case_ids = _case_ids(case_ids)
    _lock_material(case_ids)
    now = timezone.now()
    due = {case.case_id: case for case in due_cases(laboratory_date(now), case_ids=case_ids)}
    missing = [pk for pk in case_ids if pk not in due]
    if missing:
        numbers = Case.objects.filter(pk__in=missing).order_by("number")
        raise ValidationError(
            {
                "cases": NOTHING_DUE.format(
                    numbers=", ".join(numbers.values_list("number", flat=True)) or "these cases"
                )
            }
        )
    for case in due.values():
        for item in case.items:
            if _outside(case.case_id, item):
                raise ValidationError(
                    {"cases": OUTSIDE.format(identifier=item.identifier, number=case.number)}
                )
    disposal = Disposal.objects.create(method=method, authorized_by=current, authorized_at=now)
    rows = [
        DisposalItem(
            disposal=disposal,
            retain_until=item.retain_until,
            **{f"{item.kind}_id": item.pk},
        )
        for case in due.values()
        for item in case.items
    ]
    try:
        with transaction.atomic():
            DisposalItem.objects.bulk_create(rows)
    except IntegrityError as exc:
        # An item authorized meanwhile by a change that did not wait for these locks.
        raise ValidationError({"cases": NOTHING_DUE.format(numbers="these cases")}) from exc
    after = {**_facts(disposal, rows), "cases": case_ids}
    record_event(actor=current, action=AUTHORIZED, obj=disposal, after=after)
    return disposal


def _locked(disposal_id, expected_revision):
    disposal = (
        Disposal.objects.select_for_update().filter(pk=_id(disposal_id, DISPOSAL_MISSING)).first()
    )
    if disposal is None:
        raise ValidationError(DISPOSAL_MISSING)
    if disposal.revision != expected_revision:
        raise ValidationError(DISPOSAL_CHANGED)
    if disposal.cancelled_at is not None:
        raise ValidationError(IS_CANCELLED)
    if disposal.recorded_at is not None:
        raise ValidationError(IS_RECORDED)
    return disposal


def _case_of(items):
    """{(kind, pk): case id} for these disposal items."""
    found = {}
    blocks = [item.block_id for item in items if item.block_id]
    slides = [item.slide_id for item in items if item.slide_id]
    for pk, case_id in Block.objects.filter(pk__in=blocks).values_list("pk", "part__case_id"):
        found[(Kind.BLOCK, pk)] = case_id
    for pk, case_id in Slide.objects.filter(pk__in=slides).values_list("pk", "part__case_id"):
        found[(Kind.SLIDE, pk)] = case_id
    return found


def _key(item):
    return (Kind.BLOCK, item.block_id) if item.block_id else (Kind.SLIDE, item.slide_id)


@transaction.atomic
def record_disposal(*, actor, disposal_id, expected_revision, disposed_on):
    """Record that the acting account carried out disposal `disposal_id` on `disposed_on`."""
    current = _held_filer(actor)
    expected_revision = _expected_revision(expected_revision)
    if not isinstance(disposed_on, datetime.date) or isinstance(disposed_on, datetime.datetime):
        raise ValidationError({"disposed_on": "Enter a date."})
    now = timezone.now()
    if disposed_on > laboratory_date(now):
        raise ValidationError({"disposed_on": FUTURE})
    disposal = _locked(disposal_id, expected_revision)
    if disposed_on < laboratory_date(disposal.authorized_at):
        raise ValidationError({"disposed_on": BEFORE_AUTHORIZED})
    items = list(DisposalItem.objects.filter(disposal=disposal).order_by("pk"))
    cases = _case_of(items)
    _lock_material(sorted(set(cases.values())))
    due = {
        (item.kind, item.pk): item
        for case in due_cases(
            disposed_on, case_ids=sorted(set(cases.values())), exclude_disposal=disposal.pk
        )
        for item in case.items
    }
    gone = [_key(item) for item in items if _key(item) not in due]
    if gone:
        from .selectors import items_of

        labels = items_of([item for item in items if _key(item) in gone])
        raise ValidationError(
            NOT_DUE.format(identifiers=", ".join(sorted(row.identifier for row in labels.values())))
        )
    outside = sorted(
        due[_key(item)].identifier for item in items if _outside(cases[_key(item)], due[_key(item)])
    )
    if outside:
        raise ValidationError(STILL_OUTSIDE.format(identifiers=", ".join(outside)))
    before = _facts(disposal)
    filings = list(
        Filing.objects.select_for_update()
        .filter(
            Q(block_id__in=[item.block_id for item in items if item.block_id])
            | Q(slide_id__in=[item.slide_id for item in items if item.slide_id]),
            ended_at__isnull=True,
        )
        .order_by("pk")
    )
    reason = REMOVAL_REASON.format(disposal=disposal.pk)
    for filing in filings:
        filing.ended_at = max(now, filing.filed_at)
        filing.ended_by = current
        filing.removal_reason = reason
        filing.save(update_fields=["ended_at", "ended_by", "removal_reason"])
    disposal.disposed_by, disposal.disposed_on = current, disposed_on
    disposal.recorded_at = max(now, disposal.authorized_at)
    disposal.revision += 1
    disposal.save(update_fields=["disposed_by", "disposed_on", "recorded_at", "revision"])
    record_event(
        actor=current,
        action=RECORDED,
        obj=disposal,
        before=before,
        after={**_facts(disposal), "filings_ended": [filing.pk for filing in filings]},
    )
    return disposal


@transaction.atomic
def cancel_disposal(*, actor, disposal_id, expected_revision, reason):
    """Cancel a disposal not yet carried out, with a reason. Its items may be authorized again."""
    current = _held_authorizer(actor)
    expected_revision = _expected_revision(expected_revision)
    reason = _reason(reason)
    disposal = _locked(disposal_id, expected_revision)
    before = _facts(disposal)
    disposal.cancelled_by = current
    disposal.cancelled_at = max(timezone.now(), disposal.authorized_at)
    disposal.cancel_reason = reason
    disposal.revision += 1
    disposal.save(update_fields=["cancelled_by", "cancelled_at", "cancel_reason", "revision"])
    DisposalItem.objects.filter(disposal=disposal).update(released=True)
    record_event(
        actor=current,
        action=CANCELLED,
        obj=disposal,
        before=before,
        after=_facts(disposal),
        reason=reason,
    )
    return disposal


__all__ = ["authorize_disposal", "cancel_disposal", "record_disposal"]
