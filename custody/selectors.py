"""Case custody for staff, drawn in the case page's one_reading or the history's own."""

from dataclasses import dataclass
from datetime import datetime

from cases.status import is_closed
from consultations import return_guards
from core.signoffs import name_of
from referrals import guards
from stations.identifiers import Item
from stations.models import Kind, Outcome, Scan, Station

from . import evidence, material
from .models import Action, CustodyEvent, Location, LocationKind
from .permissions import can_handover, require_manager


def locations(user):
    require_manager(user)
    return Location.objects.all()


@dataclass(frozen=True)
class Row:
    item: Item
    status: str
    location: Location | None
    handler: str
    handled_at: datetime | None
    action: str
    can_move: bool


def _person_fields(*roles):
    return [
        f"{role}__{field}" for role in roles for field in ("username", "first_name", "last_name")
    ]


def _latest(case_id):
    return (
        return_guards.custody_heads(guards.custody_heads(evidence.heads(case_id)))
        .select_related("destination__location", "handler")
        .only(
            "item_id",
            "kind",
            "action",
            "handled_at",
            "destination__location__code",
            "destination__location__name",
            "destination__location__kind",
            "destination__location__is_active",
            "destination__location__revision",
            *_person_fields("handler"),
        )
    )


def _row(record, latest, allowed):
    status = guards.OUT if latest and latest.out else record.status
    if latest and latest.returned:
        status = return_guards.RETURNED
    return Row(
        record.item,
        status,
        latest.destination.location if latest and latest.destination_id else None,
        name_of(latest.handler) if latest else "",
        latest and latest.handled_at,
        latest.get_action_display() if latest else "",
        allowed and not status,
    )


def case_panel(user, facts):
    """Every historical item, one entry per permanent key, even with multiple containers."""
    case = material.case_key(user, facts.pk)
    allowed = {
        kind: not is_closed(case.status) and can_handover(user, kind)
        for kind in (Kind.PART, Kind.BLOCK, Kind.SLIDE)
    }
    latest = {(event.kind, event.item_id): event for event in _latest(case.pk)}
    return tuple(
        _row(record, latest.get((record.item.kind, record.item.pk)), allowed[record.item.kind])
        for record in material.items(case)
    )


@dataclass(frozen=True)
class Place:
    code: str
    name: str
    kind: LocationKind

    def __str__(self):
        return f"{self.code} · {self.name}"


def place(revision):
    return Place(revision.code, revision.name, LocationKind(revision.kind)) if revision else None


@dataclass(frozen=True)
class Entry:
    pk: int | None
    action: str
    station: str
    outcome: str
    occurred_at: datetime
    recorded_at: datetime | None
    actor: str
    relinquished_by: str = ""
    received_by: str = ""
    handler: str = ""
    source: Place | None = None
    destination: Place | None = None
    reason: str = ""
    corrects_id: int | None = None
    legacy: bool = False


def _events(case_id, kind, item_id):
    # Project only the label of the station and outcome. A mismatch does not reveal
    # the identity of the other case, its expected item or its operator's selection.
    people = ("actor", "handler", "relinquished_by", "received_by")
    rows = (
        CustodyEvent.objects.filter(case_id=case_id, kind=kind, item_id=item_id)
        .select_related("source", "destination", "scan", *people)
        .only(
            "previous_id",
            "action",
            "occurred_at",
            "recorded_at",
            "reason",
            "source__code",
            "source__name",
            "source__kind",
            "destination__code",
            "destination__name",
            "destination__kind",
            "scan__station",
            "scan__outcome",
            *_person_fields(*people),
        )
        .order_by("occurred_at", "recorded_at", "pk")
    )
    entries = [
        Entry(
            row.pk,
            row.get_action_display(),
            Station(row.scan.station).label if row.scan_id else "",
            Outcome(row.scan.outcome).label if row.scan_id else "",
            row.occurred_at,
            row.recorded_at,
            name_of(row.actor),
            name_of(row.relinquished_by) if row.relinquished_by_id else "",
            name_of(row.received_by) if row.received_by_id else "",
            name_of(row.handler) if row.handler_id else "",
            place(row.source),
            place(row.destination),
            row.reason,
            row.previous_id if row.action == Action.CORRECTED else None,
        )
        for row in rows
    ]
    # Old releases can still append scans during an upgrade. Never invent a location
    # or infer a handling entry from one of those earlier checks.
    prior = (
        Scan.objects.filter(
            scanned_case_id=case_id, scanned_kind=kind, scanned_id=item_id, custody__isnull=True
        )
        .select_related("actor")
        .only("station", "outcome", "scanned_at", *_person_fields("actor"))
        .order_by("scanned_at", "pk")
    )
    entries.extend(
        Entry(
            None,
            "Scan",
            scan.get_station_display(),
            scan.get_outcome_display(),
            scan.scanned_at,
            None,
            name_of(scan.actor),
            legacy=True,
        )
        for scan in prior
    )
    return tuple(
        sorted(
            entries,
            key=lambda entry: (
                entry.occurred_at,
                entry.recorded_at or entry.occurred_at,
                entry.pk or 0,
            ),
        )
    )


@dataclass(frozen=True)
class History:
    case_id: int
    number: str
    patient_id: int  # Only for the case access note.
    is_demonstration: bool
    row: Row
    closed: bool
    events: tuple[Entry, ...]
    locations: tuple[Location, ...]
    token: str
    correction_token: str
    received: bool


def history(user, *, case_id, kind, item_id):
    case = material.case_key(user, case_id)
    record = material.one_item(case, kind, item_id)
    latest = _latest(case_id).filter(kind=kind, item_id=item_id).first()
    closed = is_closed(case.status)
    row = _row(record, latest, not closed and can_handover(user, kind))
    places = ()
    token = correction = ""
    if row.can_move:
        places = evidence.offered(internal=record.received)
        token = evidence.issue(user, record, latest, places)
        if latest and not latest.resolved and not latest.restored:
            correction = evidence.issue(user, record, latest, places, correction=True)
    return History(
        case.pk,
        case.number,
        case.patient_id,
        case.is_demonstration,
        row,
        closed,
        _events(case_id, kind, item_id),
        places,
        token,
        correction,
        record.received,
    )
