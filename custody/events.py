"""Append operations inside the service that authorized and locked the work.

Only handling advances the chain. A lookup or mismatch can observe an item of another case.
Take no lock on that case or its catalog. The previous event and the source revision sampled
in the same statement as the clock are permanent, even if either changes before this insert.
"""

from dataclasses import dataclass
from datetime import datetime

from django.db import connection

from core.audit import record_event
from stations.models import Kind, Outcome

from .models import Action, CustodyEvent

RECORDED = "custody.recorded"


@dataclass(frozen=True)
class Position:
    occurred_at: datetime
    previous_id: int | None
    source_id: int | None
    location_id: int | None
    revision: int | None
    kind: str | None
    handler_id: int | None
    handled_at: datetime | None


def position(case_id, kind, item_id):
    """Sample the latest handling, today's name of its destination and one database time.

    With no handling yet the single row still gives the clock. If the clock went backwards
    the predecessor's time is a tie. The chain, not the clock, determines the latest handler.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("Read custody within the transaction of the change.")
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT greatest(statement_timestamp(), head.occurred_at), head.id,
                   source.id, source.location_id, source.revision, source.kind,
                   head.handler_id, head.handled_at
            FROM (VALUES (1)) anchor(n)
            LEFT JOIN (
                SELECT id, occurred_at, handler_id, handled_at, destination_id
                FROM custody_custodyevent
                WHERE case_id = %s AND kind = %s AND item_id = %s AND action <> 'observed'
                ORDER BY id DESC LIMIT 1
            ) head ON true
            LEFT JOIN custody_locationrevision old ON old.id = head.destination_id
            LEFT JOIN custody_location place ON place.id = old.location_id
            LEFT JOIN custody_locationrevision source
                ON source.location_id = place.id AND source.revision = place.revision
            """,
            [case_id, kind, item_id],
        )
        return Position(*cursor.fetchone())


def append(*, actor, case_id, kind, item_id, action, seen, destination_id, handler_id, **evidence):
    if not connection.in_atomic_block:
        raise RuntimeError("Append custody within the transaction of the change.")
    handled_at = seen.handled_at if action == Action.CORRECTED else seen.occurred_at
    entry = CustodyEvent.objects.create(
        actor=actor,
        case_id=case_id,
        kind=kind,
        item_id=item_id,
        action=action,
        occurred_at=seen.occurred_at,
        previous_id=seen.previous_id,
        source_id=seen.source_id,
        destination_id=destination_id,
        handler_id=handler_id,
        handled_at=handled_at if handler_id is not None else None,
        **evidence,
    )
    record_event(
        actor=actor,
        action=RECORDED,
        obj=entry,
        after={
            "case": case_id,
            "kind": kind,
            "item": item_id,
            "action": action,
            "previous": entry.previous_id,
            "source_revision": entry.source_id,
            "destination_revision": entry.destination_id,
            "scan": entry.scan_id,
            "checked_slide": entry.checked_slide_id,
        },
        reason=entry.reason,
    )
    return entry


def scanned(*, actor, scan, seen, proposed_location_id, placement):
    """One observation per scan, or handling for a new station match."""
    verified = scan.outcome == Outcome.MATCHED
    material = scan.scanned_kind in (Kind.PART, Kind.BLOCK, Kind.SLIDE)
    return append(
        actor=actor,
        case_id=scan.scanned_case_id,
        kind=scan.scanned_kind if material else "",
        item_id=scan.scanned_id if material else None,
        action=Action.VERIFIED if verified else Action.OBSERVED,
        seen=seen,
        destination_id=placement.pk if verified and placement else seen.source_id,
        handler_id=actor.pk if verified else None,
        scan=scan,
        proposed_location_id=proposed_location_id,
    )


def checked(*, actor, case_id, slide, seen):
    """The successful, single-slide identifier check, never a batch or a prior status."""
    return append(
        actor=actor,
        case_id=case_id,
        kind=Kind.SLIDE,
        item_id=slide.pk,
        action=Action.CHECKED,
        seen=seen,
        destination_id=seen.source_id,
        handler_id=actor.pk,
        checked_slide=slide,
    )
