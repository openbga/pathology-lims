"""Staff inventory, immutable history and reviewed return choices for one consultation.

Call page selectors in one_reading and record access for the case displayed.
Returns are independent of the open-work scope and of report delivery.
"""

from dataclasses import dataclass
from datetime import date, datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import F, OuterRef, Prefetch, Subquery

from accounts.models import User
from accounts.roles import has_role
from archive.guards import gone
from cases.models import Case
from cases.permissions import can_accession, require_accessioner
from cases.selectors import case_records
from core.signoffs import name_of
from custody import material
from custody.evidence import heads
from custody.models import LocationKind, LocationRevision
from custody.permissions import can_handover, require_handover
from further_work.status import outstanding, work_count
from histology.models import Slide
from processing.models import Member as ProcessingMember
from reports.models import ReportVersion
from requisitions.status import issue_sequence
from stain_runs.models import Member as StainMember
from stations.models import Kind

from . import return_evidence as evidence
from . import return_guards
from .models import (
    ReceiptLine,
    ReturnAction,
    ReturnBatch,
    ReturnLine,
    ReturnRevision,
    SourceRevision,
)
from .selectors import receipt_lines


def _reader(user):
    if not material.valid_id(getattr(user, "pk", None)):
        raise PermissionDenied
    current = User.objects.only("is_active", "client_id").filter(pk=user.pk).first()
    if not current:
        raise PermissionDenied
    return current


def _case(user, case_id):
    scope = case_records(user)
    if not material.valid_id(case_id):
        raise Case.DoesNotExist
    source = SourceRevision.objects.filter(consultation_id=OuterRef("pk")).order_by("-sequence")
    issued = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    return (
        scope.filter(consultation__isnull=False)
        .annotate(
            source_id=Subquery(source.values("pk")[:1]), issued_id=Subquery(issued.values("pk")[:1])
        )
        .values_list(
            "pk",
            "number",
            "revision",
            "patient_id",
            "patient__revision",
            "is_demonstration",
            "received_at",
            "cancelled_at",
            "issued_id",
            "source_id",
            "client_id",
            "client__revision",
            "client__name",
            "site_id",
            "site__revision",
            "site__name",
            named=True,
        )
        .get(pk=case_id)
    )


def owed(user, case_id):
    user = _reader(user)
    case = _case(user, case_id)
    return receipt_lines(user, case.pk).filter(pk__in=return_guards.due())


def _context(case):
    return (
        case.revision,
        case.patient_id,
        case.patient__revision,
        case.issued_id,
        bool(case.cancelled_at),
        case.source_id,
        case.client_id,
        case.client__revision,
        case.site_id,
        case.site__revision,
    )


def _busy(case):
    """Only unresolved work that still needs this item reserves it.

    Rejecting a part or cancelling a case ends its recut and order obligations.
    An open run still accounts for its actual members until it ends.
    """
    blocks = ProcessingMember.objects.filter(
        expected__case_id=case.pk, expected__run__end=None
    ).values_list("expected__block_id", flat=True)
    slides = StainMember.objects.filter(
        expected__case_id=case.pk, expected__run__result=None
    ).values_list("slide_id", flat=True)
    busy = {(Kind.BLOCK, pk) for pk in blocks} | {(Kind.SLIDE, pk) for pk in slides}
    if not case.cancelled_at:
        recuts = Slide.objects.filter(
            part__case_id=case.pk, part__rejection=None, to_cut_again=True, replacement=None
        ).values_list("pk", "block_id")
        for slide, block in recuts:
            busy.add((Kind.SLIDE, slide))
            if block:
                busy.add((Kind.BLOCK, block))
        for block, slide, parent in (
            outstanding()
            .filter(case_id=case.pk)
            .values_list("block_id", "slide_id", "slide__block_id")
        ):
            if block or parent:
                busy.add((Kind.BLOCK, block or parent))
            if slide:
                busy.add((Kind.SLIDE, slide))
    return busy


@dataclass(frozen=True)
class Item:
    pk: int
    kind: Kind
    item_id: int
    identifier: str
    status: str
    location: str
    batch_id: int | None
    unavailable: str


@dataclass(frozen=True)
class Revision:
    pk: int
    sequence: int
    action: ReturnAction
    returned_on: date
    carrier: str
    actor: str
    recorded_at: datetime
    reason: str


@dataclass(frozen=True)
class Batch:
    pk: int
    location: str
    client: str
    site: str
    items: tuple[Item, ...]
    current: Revision
    revisions: tuple[Revision, ...]
    voided: bool
    correct_token: str
    void_token: str
    void_unavailable: str


@dataclass(frozen=True)
class Options:
    case_id: int
    number: str
    patient_id: int
    is_demonstration: bool
    client: str
    site: str
    signed: bool
    cancelled: bool
    items: tuple[Item, ...]
    owed: tuple[Item, ...]
    actionable: tuple[Item, ...]
    locations: tuple[LocationRevision, ...]
    token: str
    batches: tuple[Batch, ...]


@dataclass(frozen=True)
class Review:
    items: tuple[Item, ...]
    location: LocationRevision
    client: str
    site: str
    token: str


@dataclass(frozen=True)
class _Inventory:
    items: dict[int, Item]
    receipts: dict[int, ReceiptLine]
    latest: dict
    allowed: set[Kind]
    locations: tuple[LocationRevision, ...]
    reading: str


def _inventory(user, case, records):
    materials = {(r.item.kind, r.item.pk): r for r in records if r.received}
    latest = {
        (e.kind, e.item_id): e for e in heads(case.pk).select_related("destination__location")
    }
    returned = return_guards.effective().filter(receipt_id=OuterRef("pk")).values("batch_id")
    lines = (
        receipt_lines(user, case.pk)
        .select_related(None)
        .only("kind", "part_id", "slide_id", "block_id")
        .annotate(batch_id=Subquery(returned[:1]))
    )
    allowed = set()
    if can_accession(user):
        allowed = {kind for kind in (Kind.PART, Kind.BLOCK, Kind.SLIDE) if can_handover(user, kind)}
    busy = _busy(case)
    away = gone(
        [pk for kind, pk in materials if kind == Kind.BLOCK],
        [pk for kind, pk in materials if kind == Kind.SLIDE],
    )
    items, receipts, facts = {}, {}, []
    for line in lines:
        key = line.material_kind, line.item_id
        record = materials[key]
        head = latest.get(key)
        place = head.destination.location if head and head.destination_id else None
        reason = ""
        if line.batch_id:
            reason = return_guards.RETURNED
        elif key in away:
            reason = away[key]
        elif not place or place.kind == LocationKind.EXTERNAL:
            reason = "No recorded location inside the laboratory"
        elif key in busy:
            reason = "In use for other work"
        elif not (case.cancelled_at or case.issued_id or record.status):
            reason = "Case still open"
        elif line.material_kind not in allowed:
            reason = "Your role cannot return this item"
        items[line.pk] = Item(
            line.pk,
            *key,
            record.item.identifier,
            record.status,
            str(place) if place else "Unknown",
            line.batch_id,
            reason,
        )
        receipts[line.pk] = line
        facts.append(
            (
                line.pk,
                line.revision_id,
                record.revisions,
                record.status,
                line.batch_id,
                head and head.pk,
                place and place.revision,
                reason,
            )
        )
    locations = ()
    if any(not row.unavailable for row in items.values()):
        locations = tuple(
            LocationRevision.objects.filter(
                revision=F("location__revision"), is_active=True, kind=LocationKind.EXTERNAL
            ).order_by("name", "pk")
        )
    reading = evidence.digest(
        _context(case),
        issue_sequence(case.pk),
        work_count(case.pk),
        facts,
        [place.pk for place in locations],
    )
    return _Inventory(items, receipts, latest, allowed, locations, reading)


def _selection(user, stock, keys, location_revision_id):
    selected = tuple(item for item in stock.items.values() if item.pk in keys)
    for kind in {row.kind for row in selected}:
        require_handover(user, kind)
    if len(selected) != len(keys) or any(row.unavailable for row in selected):
        raise ValidationError({"line_ids": "Choose only items available for return on this case."})
    destination = next((r for r in stock.locations if r.pk == location_revision_id), None)
    if not destination:
        raise ValidationError({"location_revision_id": "Choose an active outside location."})
    return selected, destination


def review(user, case_id, *, token, line_ids, location_revision_id):
    user = _reader(user)
    require_accessioner(user)
    case = _case(user, case_id)
    claim = evidence.read(user, "select", case_id, token)
    keys = evidence.selected(line_ids, location_revision_id)
    stock = _inventory(user, case, material.items(case))
    if claim.reading != stock.reading:
        evidence.changed()
    items, location = _selection(user, stock, keys, location_revision_id)
    token = evidence.issue(
        user, ReturnAction.RETURNED, case_id, evidence.digest(stock.reading, keys, location.pk)
    )
    return Review(items, location, case.client__name, case.site__name or "", token)


def _batches(case):
    lines = ReturnLine.objects.select_related("sent__source__location", "sent__previous").order_by(
        "receipt__sequence"
    )
    revisions = (
        ReturnRevision.objects.select_related("actor")
        .only(
            "batch_id",
            "sequence",
            "action",
            "returned_on",
            "carrier",
            "time_zone",
            "recorded_at",
            "actor__first_name",
            "actor__last_name",
            "actor__username",
            "reason",
        )
        .order_by("sequence")
    )
    return (
        ReturnBatch.objects.filter(source__consultation_id=case.pk)
        .select_related("source__client", "source__site", "location_revision__location")
        .only(
            "source__client__name",
            "source__client__revision",
            "source__site__name",
            "source__site__revision",
            "location_revision__code",
            "location_revision__name",
            "location_revision__location__revision",
            "confirmed_client_id",
            "item_count",
        )
        .prefetch_related(
            Prefetch("lines", queryset=lines), Prefetch("revisions", queryset=revisions)
        )
        .order_by("-pk")
    )


def _change_reading(stock, batch, revision, lines):
    return evidence.digest(
        stock.reading,
        batch.pk,
        revision.pk,
        batch.source.client.revision,
        batch.source.site and batch.source.site.revision,
        batch.location_revision.location.revision,
        [(line.sent_id, line.sent.source.location.revision) for line in lines],
    )


def _unchanged(stock, lines):
    for line in lines:
        item = stock.items[line.receipt_id]
        head = stock.latest.get((item.kind, item.item_id))
        if not head or head.pk != line.sent_id:
            return False
    return True


def _batch(user, case, stock, batch, supervisor):
    lines = tuple(batch.lines.all())
    history = tuple(batch.revisions.all())
    items = tuple(stock.items[line.receipt_id] for line in lines)
    revisions = tuple(
        Revision(
            r.pk,
            r.sequence,
            ReturnAction(r.action),
            r.returned_on,
            r.carrier,
            name_of(r.actor),
            r.recorded_at,
            r.reason,
        )
        for r in history
    )
    current = revisions[-1]
    voided = current.action == ReturnAction.VOIDED
    correct = void = blocked = ""
    if not voided and all(i.kind in stock.allowed for i in items) and _unchanged(stock, lines):
        reading = _change_reading(stock, batch, current, lines)
        correct = evidence.issue(user, ReturnAction.CORRECTED, case.pk, reading, batch_id=batch.pk)
        if supervisor and not all(line.sent.source.location.is_active for line in lines):
            blocked = "Reactivate the original internal locations before voiding this return."
        elif supervisor:
            void = evidence.issue(
                user,
                ReturnAction.VOIDED,
                case.pk,
                reading,
                batch_id=batch.pk,
                handler_id=history[0].actor_id,
            )
    return Batch(
        batch.pk,
        str(batch.location_revision),
        batch.source.client.name,
        batch.source.site.name if batch.source.site else "",
        items,
        current,
        revisions,
        voided,
        correct,
        void,
        blocked,
    )


def options(user, case_id):
    user = _reader(user)
    case = _case(user, case_id)
    stock = _inventory(user, case, material.items(case))
    supervisor = has_role(user, "supervisor")
    batches = tuple(_batch(user, case, stock, b, supervisor) for b in _batches(case))
    items = tuple(stock.items.values())
    actionable = tuple(row for row in items if not row.unavailable)
    token = (
        evidence.issue(user, "select", case.pk, stock.reading)
        if actionable and stock.locations
        else ""
    )
    return Options(
        case.pk,
        case.number,
        case.patient_id,
        case.is_demonstration,
        case.client__name,
        case.site__name or "",
        bool(case.issued_id),
        bool(case.cancelled_at),
        items,
        tuple(row for row in items if not row.batch_id),
        actionable,
        stock.locations,
        token,
        batches,
    )
