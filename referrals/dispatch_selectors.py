"""Case-scoped send-out records and the choices used by both pages and locked changes.

Call the page selectors in one_reading with the reading_account. As in further_work.status,
outstanding and reportable are conditions only, to be restricted to already scoped records.
"""

from dataclasses import dataclass
from datetime import date, datetime

from django.core.exceptions import PermissionDenied
from django.db.models import BooleanField, Count, F, Func, OuterRef, Prefetch, Q, Subquery

from accounts.models import User
from archive.guards import gone
from cases.models import Case
from cases.selectors import case_records, readable_cases
from catalog.models import CaseKind
from core import access
from core.models import AccessKind
from core.signoffs import name_of
from custody import material
from custody.evidence import heads
from custody.models import LocationKind, LocationRevision
from custody.permissions import can_handover, require_handover
from further_work.status import outstanding as open_orders
from processing.models import Member as ProcessingMember
from reports.models import ReportVersion
from requisitions.status import issue_sequence
from stain_runs.models import Member as StainMember
from stations.models import Kind

from . import directory
from . import dispatch_evidence as evidence
from .models import (
    Dispatch,
    DispatchAction,
    DispatchLine,
    DispatchRevision,
    LaboratoryRevision,
    ReturnAttempt,
    ReturnOutcome,
    dispatch_number,
)


def outstanding():
    """A reporting cancellation does not account for any item."""
    return DispatchLine.objects.exclude(dispatch__revisions__action=DispatchAction.VOIDED).exclude(
        attempts__outcome=ReturnOutcome.MATCHED
    )


def reportable():
    return Dispatch.objects.filter(case__cancelled_at=None).exclude(
        revisions__action__in=(DispatchAction.CANCELLED, DispatchAction.VOIDED)
    )


def _reader(user):
    if not material.valid_id(getattr(user, "pk", None)):
        raise PermissionDenied
    account = User.objects.only("is_active", "client_id").filter(pk=user.pk).first()
    if account is None:
        raise PermissionDenied
    return account


def note(request, user, case_id):
    patient_id = case_records(_reader(user)).values_list("patient_id", flat=True).get(pk=case_id)
    access.note(request, AccessKind.HISTORY, target=Case(pk=case_id), patient_id=patient_id)


def _case(user, case_id, *, records=False):
    scope = case_records(user) if records else readable_cases(user)
    scope = scope.exclude(case_type__kind=CaseKind.CLINICAL)  # it has no blocks or slides to send
    if not material.valid_id(case_id):
        raise Case.DoesNotExist
    latest = ReportVersion.objects.filter(report__case_id=OuterRef("pk")).order_by("-sequence")
    return (
        scope.annotate(target_id=Subquery(latest.values("pk")[:1]))
        .values_list(
            "pk",
            "number",
            "revision",
            "patient_id",
            "patient__revision",
            "received_at",
            "is_demonstration",
            "cancelled_at",
            "target_id",
            named=True,
        )
        .get(pk=case_id)
    )


def _context(case):
    return case.revision, case.patient_id, case.patient__revision, case.target_id


def _busy(case_id):
    """Only counted material and active work, including an order's actual output. After sign-out
    an order for a named slide also needs the block it was cut from: its output is cut there."""
    blocks = ProcessingMember.objects.filter(
        expected__case_id=case_id, expected__run__end=None
    ).values_list("expected__block_id", flat=True)
    slides = StainMember.objects.filter(
        expected__case_id=case_id, expected__run__result=None
    ).values_list("slide_id", flat=True)
    busy = {(Kind.BLOCK, pk) for pk in blocks} | {(Kind.SLIDE, pk) for pk in slides}
    orders = (
        open_orders()
        .filter(case_id=case_id)
        .values_list("block_id", "slide_id", "slide__block_id", "target_id", "events__slide_id")
    )
    for block, slide, parent, signed, output in orders:
        if block or (signed and parent):
            busy.add((Kind.BLOCK, block or parent))
        if slide:
            busy.add((Kind.SLIDE, slide))
        if output:
            busy.add((Kind.SLIDE, output))
    return busy


def _key(item):
    return f"{item.kind}:{item.pk}"


@dataclass(frozen=True)
class Choice:
    key: str
    identifier: str
    location: str
    unavailable: str


@dataclass(frozen=True)
class Options:
    case_id: int
    number: str
    signed: bool
    token: str
    laboratories: tuple[LaboratoryRevision, ...]
    items: tuple[Choice, ...]


def _inventory(user, case, records):
    latest = {
        (e.kind, e.item_id): e for e in heads(case.pk).select_related("destination__location")
    }
    out = set(outstanding().filter(dispatch__case_id=case.pk).values_list("kind", "item_id"))
    busy = _busy(case.pk)
    away = gone(
        [r.item.pk for r in records if r.item.kind == Kind.BLOCK],
        [r.item.pk for r in records if r.item.kind == Kind.SLIDE],
    )
    laboratories = tuple(directory.offered(user))
    choices = []
    facts = []
    for record in records:
        item = record.item
        if item.kind == Kind.PART or record.received:
            continue
        key = (item.kind, item.pk)
        event = latest.get(key)
        place = event.destination.location if event and event.destination_id else None
        reason = record.status
        if key in out:
            reason = "Out on a send-out"
        elif key in away:
            reason = away[key]
        elif place and place.kind == LocationKind.EXTERNAL:
            reason = "Outside the laboratory"
        elif key in busy:
            reason = "In use for other work"
        choices.append(
            Choice(_key(item), item.identifier, str(place) if place else "Unknown", reason)
        )
        facts.append((key, record.revisions, event and event.pk, place and place.revision, reason))
    reading = evidence.digest(
        _context(case), [lab.pk for lab in laboratories], issue_sequence(case.pk), facts
    )
    return laboratories, tuple(choices), reading


def options(user, case_id):
    user = _reader(user)
    require_handover(user, Kind.BLOCK)
    case = _case(user, case_id)
    labs, items, reading = _inventory(user, case, material.items(case))
    token = evidence.issue(user, DispatchAction.SENT, case.pk, reading)
    return Options(case.pk, case.number, bool(case.target_id), token, labs, items)


@dataclass(frozen=True)
class Row:
    pk: int
    number: str
    test: str
    laboratory: LaboratoryRevision
    sent_on: date
    action: DispatchAction
    item_count: int
    out_count: int
    reportable: bool


def _row(case, request, current, out_count):
    return Row(
        request.pk,
        dispatch_number(case.number, request.sequence),
        current.test,
        request.laboratory_revision,
        current.sent_on,
        DispatchAction(current.action),
        request.item_count,
        out_count,
        not case.cancelled_at
        and current.action not in (DispatchAction.VOIDED, DispatchAction.CANCELLED),
    )


@dataclass(frozen=True)
class Panel:
    can_send: bool
    rows: tuple[Row, ...]


def case_panel(user, facts):
    user = _reader(user)
    case = (
        case_records(user).values_list("pk", "number", "cancelled_at", named=True).get(pk=facts.pk)
    )
    latest = (
        DispatchRevision.objects.only("dispatch_id", "test", "sent_on", "action")
        .order_by("dispatch_id", "-sequence")
        .distinct("dispatch_id")
    )
    out = outstanding().filter(dispatch__case_id=case.pk)
    requests = (
        Dispatch.objects.filter(case_id=case.pk)
        .select_related("laboratory_revision__location_revision")
        .prefetch_related(Prefetch("revisions", queryset=latest, to_attr="current"))
        .annotate(out_count=Count("lines", filter=Q(lines__in=out)))
        .order_by("-sequence")
    )
    return Panel(
        not case.cancelled_at and can_handover(user, Kind.BLOCK),
        tuple(_row(case, r, r.current[0], r.out_count) for r in requests),
    )


def _request(case, dispatch_id, *, lock=False):
    if not material.valid_id(dispatch_id):
        raise Dispatch.DoesNotExist
    scope = Dispatch.objects.filter(case_id=case.pk).select_related(
        "laboratory_revision__location_revision"
    )
    if lock:
        scope = scope.select_for_update(of=("self",))
    return scope.annotate(
        has_source=Func("pk", function="referrals_has_source", output_field=BooleanField())
    ).get(pk=dispatch_id)


def _locations():
    return tuple(
        LocationRevision.objects.filter(is_active=True, revision=F("location__revision"))
        .exclude(kind=LocationKind.EXTERNAL)
        .order_by("name", "code")
    )


def _lines(request):
    return request.lines.select_related(
        "sent__source__location", "sent__destination__location"
    ).order_by("pk")


def _change_reading(case, request, revision, lines, out):
    return evidence.digest(
        _context(case),
        revision.pk,
        request.has_source,
        [
            (
                line.pk,
                line.pk in out,
                line.sent.destination.location.revision,
                line.sent.source.location.revision if line.sent.source_id else None,
            )
            for line in lines
        ],
    )


def _void_reading(review, lines, records):
    """A part correction can advance its own revision without changing the case."""
    return evidence.digest(
        review, [(line.sent_id, records[line.kind, line.item_id].revisions) for line in lines]
    )


def _return_reading(case, revision, line, record, locations):
    return evidence.digest(
        _context(case),
        revision.pk,
        line.pk,
        line.sent_id,
        line.sent.destination.location.revision,
        record.revisions,
        [r.pk for r in locations],
    )


@dataclass(frozen=True)
class Revision:
    pk: int
    sequence: int
    action: DispatchAction
    test: str
    sent_on: date
    carrier: str
    tracking_number: str
    actor: str
    recorded_at: datetime
    reason: str


@dataclass(frozen=True)
class Attempt:
    outcome: ReturnOutcome
    actor: str
    recorded_at: datetime
    location: str


@dataclass(frozen=True)
class Line:
    pk: int
    kind: str
    item_id: int
    identifier: str
    out: bool
    return_token: str
    attempts: tuple[Attempt, ...]


@dataclass(frozen=True)
class Detail:
    case_id: int
    number: str
    signed: bool
    row: Row
    revisions: tuple[Revision, ...]
    current: Revision
    lines: tuple[Line, ...]
    locations: tuple[LocationRevision, ...]
    can_change: bool
    correct_token: str
    cancel_token: str
    void_token: str


def detail(user, case_id, dispatch_id):
    user = _reader(user)
    case = _case(user, case_id, records=True)
    request = _request(case, dispatch_id)
    names = ("actor__first_name", "actor__last_name", "actor__username")
    history = list(
        request.revisions.select_related("actor")
        .only(
            "dispatch_id",
            "sequence",
            "action",
            "test",
            "sent_on",
            "carrier",
            "tracking_number",
            "recorded_at",
            "reason",
            *names,
        )
        .order_by("sequence")
    )
    revisions = tuple(
        Revision(
            r.pk,
            r.sequence,
            DispatchAction(r.action),
            r.test,
            r.sent_on,
            r.carrier,
            r.tracking_number,
            name_of(r.actor),
            r.recorded_at,
            r.reason,
        )
        for r in history
    )
    current = revisions[-1]
    out = set(outstanding().filter(dispatch=request).values_list("pk", flat=True))
    row = _row(case, request, current, len(out))
    allowed = not case.cancelled_at and can_handover(user, Kind.BLOCK)
    attempts = (
        ReturnAttempt.objects.select_related("actor", "returned__destination")
        .only(
            "line_id",
            "outcome",
            "recorded_at",
            "returned__destination__code",
            "returned__destination__name",
            *names,
        )
        .order_by("pk")
    )
    lines = list(_lines(request).prefetch_related(Prefetch("attempts", queryset=attempts)))
    records = {(r.item.kind, r.item.pk): r for r in material.items(case)}
    locations = _locations() if allowed and out else ()
    presented = []
    for line in lines:
        record = records[line.kind, line.item_id]
        token = ""
        if allowed and line.pk in out:
            token = evidence.issue(
                user,
                "return",
                case.pk,
                _return_reading(case, current, line, record, locations),
                dispatch_id=request.pk,
                line_id=line.pk,
            )
        scans = tuple(
            Attempt(
                ReturnOutcome(a.outcome),
                name_of(a.actor),
                a.recorded_at,
                str(a.returned.destination) if a.returned_id else "",
            )
            for a in line.attempts.all()
        )
        presented.append(
            Line(
                line.pk,
                line.kind,
                line.item_id,
                record.item.identifier,
                line.pk in out,
                token,
                scans,
            )
        )

    correct = cancel = void = ""
    if allowed and row.reportable:
        reading = _change_reading(case, request, current, lines, out)
        correct = evidence.issue(
            user, DispatchAction.CORRECTED, case.pk, reading, dispatch_id=request.pk
        )
        if not request.has_source:
            cancel = evidence.issue(
                user, DispatchAction.CANCELLED, case.pk, reading, dispatch_id=request.pk
            )
            if len(out) == len(lines):
                void = evidence.issue(
                    user,
                    DispatchAction.VOIDED,
                    case.pk,
                    _void_reading(reading, lines, records),
                    dispatch_id=request.pk,
                    handler_id=history[0].actor_id,
                )
    return Detail(
        case.pk,
        case.number,
        bool(case.target_id),
        row,
        revisions,
        current,
        tuple(presented),
        locations,
        allowed,
        correct,
        cancel,
        void,
    )
