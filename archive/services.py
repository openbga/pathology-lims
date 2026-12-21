"""Adding and moving archive boxes, and filing blocks and slides in them or removing them.

Who: archive.permissions.FILE_ROLES, checked before anything is locked and again on the account as
the change holds it (accounts.acting.hold_actor). Order: the account, then the box (FOR SHARE to
file into it, FOR UPDATE to move it), then the block or slide (custody.material.one_item), then the
item's open filing. Each change records an attributed audit event in its own transaction: ids and
the box's code, never patient information.

A block or slide is filed once its case is signed out (reports.stage.signed_out). A withdrawn
block, a rejected slide, an item out on a send-out or a loan (archive.loans), returned to a
referring laboratory, recorded at an outside location or disposed of (archive.disposals) is not
filed (available_item). Filing an
item already in another box moves it: the earlier filing ends and the new one names it.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.models import Case
from catalog.services import _expected_revision, _text, _whole, _writable, normalise_code
from consultations import return_guards
from core.audit import record_event, snapshot
from custody import events, material
from custody.models import LocationKind
from jobs.locks import share_lock
from referrals import guards
from reports.stage import signed_out
from stations.identifiers import resolve
from stations.models import Kind

from .models import PLACE_MAX, REASON_MAX, Box, DisposalItem, Filing, LoanItem
from .permissions import require_filer

BOX_CREATED = "archive.box_created"
BOX_MOVED = "archive.box_moved"
ITEM_FILED = "archive.item_filed"
ITEM_REMOVED = "archive.item_removed"

BOX_MISSING = "Choose a box from the list."
BOX_CHANGED = "This box changed. Reload it and review its position before saving again."
SAME_PLACE = "Give the box's new room, cabinet or drawer."
FILING_CHANGED = "This item is no longer in this box. Reload the box and review its contents."
UNKNOWN = "No block or slide found. Scan the full identifier again."
NOT_MATERIAL = "Scan the identifier of a block or a slide."
NOT_SIGNED = (
    "{identifier} is on a case that is not signed out. File it once the case is signed out."
)
OUTSIDE = "{identifier} is recorded at a location outside the laboratory. Record its return first."
ON_LOAN = "{identifier} is out on loan {loan}. Record its return first."
LENT = "This item is out on a loan: it comes back to this box. Record its return first."
STATUS = "{identifier} is {status}: it is not filed."
DISPOSED = "{identifier} was disposed of (disposal {disposal})."
PLACES = ("room", "cabinet", "drawer")


@dataclass(frozen=True)
class Filed:
    """What a scan did: `filing`, the open filing of the item; `identifier`, as scanned;
    `moved_from`, the code of the box it left, or blank; `already`, True when it was already filed
    in this box and nothing changed."""

    filing: Filing
    identifier: str
    moved_from: str = ""
    already: bool = False


def _held_filer(actor):
    """The acting account held until the transaction ends, its role checked again on that
    reading: a role taken away while the change waited refuses the change."""
    require_filer(actor)
    _writable()
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_filer(current)
    return current


def _id(value, message):
    if not _whole(value) or not 0 < value < 2**63:
        raise ValidationError(message)
    return value


def _place(name, value, *, required):
    value = _text(name, value).strip()
    if required and not value:
        raise ValidationError({name: f"Give the {name}."})
    if len(value) > PLACE_MAX:
        raise ValidationError({name: f"Keep the {name} to {PLACE_MAX} characters."})
    return value


def _places(room, cabinet, drawer):
    return {
        "room": _place("room", room, required=True),
        "cabinet": _place("cabinet", cabinet, required=True),
        "drawer": _place("drawer", drawer, required=False),
    }


def _reason(value):
    value = _text("reason", value).strip()
    if not value:
        raise ValidationError({"reason": "A reason is required."})
    if len(value) > REASON_MAX:
        raise ValidationError({"reason": f"Keep the reason to {REASON_MAX:,} characters."})
    return value


@transaction.atomic
def create_box(*, actor, code, room, cabinet, drawer=""):
    current = _held_filer(actor)
    box = Box(
        code=normalise_code(_text("code", code)),
        created_by=current,
        **_places(room, cabinet, drawer),
    )
    box.full_clean()
    try:
        with transaction.atomic():
            box.save()
    except IntegrityError as exc:
        # A box saved meanwhile with the same code.
        raise ValidationError({"code": "Another box already uses this code."}) from exc
    record_event(actor=current, action=BOX_CREATED, obj=box, after=snapshot(box))
    return box


@transaction.atomic
def move_box(*, actor, box_id, expected_revision, room, cabinet, drawer, reason):
    """Record the box's new position. Everything filed in it moves with it."""
    current = _held_filer(actor)
    box_id = _id(box_id, BOX_MISSING)
    expected_revision = _expected_revision(expected_revision)
    places = _places(room, cabinet, drawer)
    reason = _reason(reason)
    box = Box.objects.select_for_update().filter(pk=box_id).first()
    if box is None:
        raise ValidationError(BOX_MISSING)
    if box.revision != expected_revision:
        raise ValidationError(BOX_CHANGED)
    before = snapshot(box)
    if all(getattr(box, name) == places[name] for name in PLACES):
        raise ValidationError(SAME_PLACE)
    for name in PLACES:
        setattr(box, name, places[name])
    box.revision += 1
    box.full_clean()
    box.save(update_fields=[*PLACES, "revision"])
    record_event(
        actor=current, action=BOX_MOVED, obj=box, before=before, after=snapshot(box), reason=reason
    )
    return box


def _facts(filing, case_id):
    return {
        "box": filing.box_id,
        "block": filing.block_id,
        "slide": filing.slide_id,
        "case": case_id,
        "previous": filing.previous_id,
    }


def _refused(identifier, message):
    return ValidationError({"identifier": message.format(identifier=identifier)})


@sensitive_variables("identifier")
def available_item(current, identifier, *, not_signed):
    """The block or slide whose full identifier was scanned, as (stations Item, case key), its row
    locked (custody.material.one_item): on a signed-out case, neither withdrawn nor rejected, not
    out on a send-out or a loan, not returned to a referring laboratory, not recorded at an
    outside location and not disposed of. Each refusal names the field; `not_signed` words the one
    for a case not signed out. Filing and sending out on a loan both check an item so."""
    item = resolve(current, identifier)
    if item is None:
        raise ValidationError({"identifier": UNKNOWN})
    if item.kind not in (Kind.BLOCK, Kind.SLIDE):
        raise ValidationError({"identifier": NOT_MATERIAL})
    if not Case.objects.filter(signed_out(), pk=item.case_id, cancelled_at__isnull=True).exists():
        raise _refused(identifier, not_signed)
    case = material.case_key(current, item.case_id)
    record = material.one_item(case, item.kind, item.pk, lock=True)
    if record.status:
        raise _refused(identifier, STATUS.replace("{status}", record.status.lower()))
    disposal = (
        DisposalItem.objects.filter(
            **{f"{item.kind}_id": item.pk}, released=False, disposal__recorded_at__isnull=False
        )
        .values_list("disposal_id", flat=True)
        .first()
    )
    if disposal is not None:
        raise _refused(identifier, DISPOSED.replace("{disposal}", str(disposal)))
    held = {"blocks" if item.kind == Kind.BLOCK else "slides": [item.pk]}
    try:
        guards.require_internal(**held)
        return_guards.require_available(**held)
    except ValidationError as exc:
        raise ValidationError({"identifier": exc.messages}) from None
    if events.position(case.pk, item.kind, item.pk).kind == LocationKind.EXTERNAL:
        raise _refused(identifier, OUTSIDE)
    loan = (
        LoanItem.objects.filter(**{f"{item.kind}_id": item.pk}, returned_at__isnull=True)
        .values_list("loan_id", flat=True)
        .first()
    )
    if loan is not None:
        raise _refused(identifier, ON_LOAN.replace("{loan}", str(loan)))
    return item, case


@sensitive_variables("identifier")
@transaction.atomic
def file_item(*, actor, box_id, identifier):
    """File the block or slide whose full identifier was scanned in box `box_id`."""
    current = _held_filer(actor)
    box_id = _id(box_id, BOX_MISSING)
    identifier = _text("identifier", identifier).strip()
    if box_id not in share_lock(Box, [box_id]):
        raise ValidationError(BOX_MISSING)
    item, case = available_item(current, identifier, not_signed=NOT_SIGNED)

    open_filing = (
        Filing.objects.select_for_update(of=("self",))
        .select_related("box")
        .filter(**{f"{item.kind}_id": item.pk}, ended_at__isnull=True)
        .first()
    )
    if open_filing is not None and open_filing.box_id == box_id:
        return Filed(open_filing, identifier, already=True)
    now = timezone.now()
    if open_filing is not None:
        open_filing.ended_at = max(now, open_filing.filed_at)
        open_filing.ended_by = current
        open_filing.save(update_fields=["ended_at", "ended_by"])
    filing = Filing.objects.create(
        box_id=box_id,
        previous=open_filing,
        filed_by=current,
        filed_at=now if open_filing is None else open_filing.ended_at,
        **{f"{item.kind}_id": item.pk},
    )
    record_event(
        actor=current,
        action=ITEM_FILED,
        obj=filing,
        before=_facts(open_filing, case.pk) if open_filing else None,
        after=_facts(filing, case.pk),
    )
    return Filed(filing, identifier, moved_from=open_filing.box.code if open_filing else "")


@transaction.atomic
def remove_item(*, actor, box_id, filing_id, reason):
    """Take the item of filing `filing_id` out of box `box_id`, with a reason (filed in error, say).
    It is then filed nowhere until someone files it again."""
    current = _held_filer(actor)
    box_id = _id(box_id, BOX_MISSING)
    filing_id = _id(filing_id, FILING_CHANGED)
    reason = _reason(reason)
    seen = Filing.objects.filter(pk=filing_id, box_id=box_id).values("block_id", "slide_id").first()
    if seen is None:
        raise ValidationError(FILING_CHANGED)
    kind, item_id = (
        (Kind.BLOCK, seen["block_id"]) if seen["block_id"] else (Kind.SLIDE, seen["slide_id"])
    )
    cases = (
        Case.objects.filter(parts__blocks__pk=item_id)
        if kind == Kind.BLOCK
        else Case.objects.filter(parts__slides__pk=item_id)
    )
    case_id = cases.values_list("pk", flat=True).first()
    # The item's row first, as filing and sending out on a loan lock it (available_item): a loan
    # being written for this item meanwhile is then seen below.
    material.one_item(material.case_key(current, case_id), kind, item_id, lock=True)
    filing = (
        Filing.objects.select_for_update()
        .filter(pk=filing_id, box_id=box_id, ended_at__isnull=True)
        .first()
    )
    if filing is None:
        raise ValidationError(FILING_CHANGED)
    if LoanItem.objects.filter(**{f"{kind}_id": item_id}, returned_at__isnull=True).exists():
        raise ValidationError(LENT)
    before = _facts(filing, case_id)
    filing.ended_at = max(timezone.now(), filing.filed_at)
    filing.ended_by = current
    filing.removal_reason = reason
    filing.save(update_fields=["ended_at", "ended_by", "removal_reason"])
    record_event(
        actor=current,
        action=ITEM_REMOVED,
        obj=filing,
        before=before,
        after={**before, "removed": True},
        reason=reason,
    )
    return filing


__all__ = ["Filed", "create_box", "file_item", "move_box", "remove_item"]
