"""Record a lookup, a station check or a fresh assembly inventory.

Hold the acting account, any locations selected and the case in that order. General
lookups, including misses, serialize only retries of the same signed submission. Checks
never change histology. Only a fresh match can confirm an explicitly selected location.
"""

from dataclasses import dataclass, replace

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.models import Case
from cases.services import lock_case_parts
from core.audit import record_event
from core.concurrency import at_read_committed
from core.signoffs import name_of
from custody import events, evidence
from custody import station as custody_station
from custody.selectors import Place, place

from . import selectors, submissions
from .identifiers import Item, resolve
from .models import Inventory, Kind, Outcome, Scan, Station
from .permissions import require_scanner

SCANNED = "stations.scanned"
STARTED = "stations.inventory_started"
LOOKUP_LOCK = 19609


@dataclass(frozen=True)
class ScanResult:
    outcome: Outcome
    item: Item | None
    confirmed: int | None
    material: str
    inventory_id: int | None
    verified_at: Place | None
    operator: str
    scan_id: int


def _hold(actor):
    if not at_read_committed():
        raise ValidationError("Scanning requires READ COMMITTED isolation.")
    current = hold_actor(actor) if getattr(actor, "pk", None) else None
    if current is None:
        raise PermissionDenied
    return current


def _result(scan, item, user, verified_at=None):
    confirmed = None
    if scan.station in selectors.PAIRED and scan.outcome != Outcome.STALE:
        confirmed = scan.confirmed_id
        if confirmed is None and scan.outcome == Outcome.MATCHED:
            confirmed = scan.pk
    return ScanResult(
        Outcome(scan.outcome),
        item,
        confirmed,
        scan.material,
        scan.inventory_id,
        place(verified_at),
        name_of(user),
        scan.pk,
    )


def _retry(user, submission, item, location_id=None):
    saved = (
        Scan.objects.filter(submission_id=submission.pk, actor=user)
        .select_related("custody__destination")
        .first()
    )
    if saved is None:
        return None
    # Re-resolve within today's scope. A different known label needs its own submission.
    resolved = (item.kind, item.pk) if item else ("", None)
    if (saved.scanned_kind, saved.scanned_id) != resolved:
        raise ValidationError(submissions.INVALID)
    entry = getattr(saved, "custody", None)
    if location_id != (entry and entry.proposed_location_id):
        raise ValidationError(submissions.INVALID)
    if location_id and saved.outcome == Outcome.MATCHED:
        if not custody_station.still_current(entry):
            return replace(_result(saved, item, user), outcome=Outcome.STALE, confirmed=None)
        return _result(saved, item, user, entry.destination)
    return _result(saved, item, user)


def _record(user, target, submission, item, outcome, location_id=None, placement=None):
    scanned_case = item.case_id if item else None
    seen = events.position(scanned_case, item.kind if item else "", item.pk if item else None)
    scan = Scan.objects.create(
        scanned_at=seen.occurred_at,
        actor=user,
        submission_id=submission.pk,
        case_id=target.case_id or scanned_case,
        station=target.station,
        source_kind=target.kind,
        source_id=target.item_id,
        material=submission.material,
        confirmed_id=submission.confirmed,
        inventory_id=submission.inventory,
        scanned_case_id=scanned_case,
        scanned_kind=item.kind if item else "",
        scanned_id=item.pk if item else None,
        outcome=outcome,
    )
    events.scanned(
        actor=user, scan=scan, seen=seen, proposed_location_id=location_id, placement=placement
    )
    record_event(
        actor=user,
        action=SCANNED,
        obj=scan,
        after={
            "case": scan.case_id,
            "station": scan.station,
            "source_kind": scan.source_kind,
            "source_id": scan.source_id,
            "confirmed": scan.confirmed_id,
            "inventory": scan.inventory_id,
            "scanned_case": scanned_case,
            "scanned_kind": scan.scanned_kind,
            "scanned_id": scan.scanned_id,
            "outcome": scan.outcome,
        },
    )
    return _result(scan, item, user, placement if outcome == Outcome.MATCHED else None)


@sensitive_variables()
@transaction.atomic
def lookup(*, actor, token, identifier):
    """A general scan can read historical items. Never treat it as a station match."""
    current = _hold(actor)
    require_scanner(current, Station.LOOKUP)
    target = submissions.LOOKUP
    submission = submissions.read(current, target, token)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)", [LOOKUP_LOCK, submission.pk.int % (2**31)]
        )
    item = resolve(current, identifier)
    return _retry(current, submission, item) or _record(
        current, target, submission, item, Outcome.FOUND if item else Outcome.UNKNOWN
    )


def _outcome(user, target, submission, item, *, placing=False):
    try:
        work = selectors.expectation(user, target, submission.confirmed, lock=True)
    except Case.DoesNotExist:
        # A previously authorized source was withdrawn or rejected.
        return Outcome.STALE
    if (
        submission.material != work.material
        or submission.confirmed != work.confirmed
        or submission.inventory != work.inventory_id
        or work.changed
        or not work.expected
    ):
        return Outcome.STALE
    if item is None:
        return Outcome.UNKNOWN
    if item not in work.expected:
        return Outcome.MISMATCH
    if item in work.out:
        return Outcome.STALE
    if selectors.inventory_matches(work).filter(scanned_id=item.pk).exists():
        return Outcome.ALREADY
    if placing and submission.heads != evidence.station_heads(work.expected):
        return Outcome.STALE
    return Outcome.MATCHED


@sensitive_variables()
@transaction.atomic
def verify(*, actor, token, identifier, case_id, station, kind, item_id, location_id=None):
    """Check a physical identifier against the same selected work shown to the operator."""
    current = _hold(actor)
    target = submissions.selection(current, station, case_id, kind, item_id)
    submission = submissions.read(current, target, token)
    if location_id is not None:
        custody_station.hold_locations(
            case_id, resolve(current, identifier), location_id, submission
        )
    lock_case_parts(actor=current, case_id=case_id)
    item = resolve(current, identifier)
    retry = _retry(current, submission, item, location_id)
    outcome = _outcome(
        current, target, submission, item, placing=location_id is not None and retry is None
    )
    if retry:
        # Keep the original history but never present an obsolete match as current.
        return (
            replace(retry, outcome=Outcome.STALE, confirmed=None, verified_at=None)
            if outcome == Outcome.STALE
            else retry
        )
    placement = None
    if location_id is not None:
        placement = custody_station.placement(location_id, submission)
        if outcome == Outcome.MATCHED and not placement:
            outcome = Outcome.STALE
    return _record(current, target, submission, item, outcome, location_id, placement)


@transaction.atomic
def start_inventory(*, actor, case_id, token):
    """Start explicitly, once per submission. Never carry forward an earlier count."""
    current = _hold(actor)
    target = submissions.selection(current, Station.ASSEMBLY, case_id, Kind.CASE, case_id)
    submission = submissions.read(current, target, token, start=True)
    lock_case_parts(actor=current, case_id=case_id)
    work = selectors.expectation(current, target, lock=True)
    previous = Inventory.objects.filter(
        submission_id=submission.pk, actor=current, case_id=case_id
    ).first()
    if previous and previous.pk == work.inventory_id and not work.changed:
        return previous.pk
    if (
        previous
        or work.out
        or not work.expected
        or submission.material != work.material
        or submission.inventory != work.inventory_id
        or submission.scanned != selectors.inventory_matches(work).count()
    ):
        raise ValidationError("The inventory changed. Review the current list and start again.")
    inventory = Inventory.objects.create(
        actor=current,
        submission_id=submission.pk,
        case_id=case_id,
        material=work.material,
        slide_ids=[item.pk for item in work.expected],
    )
    record_event(
        actor=current,
        action=STARTED,
        obj=inventory,
        after={"case": case_id, "station": target.station, "slides": inventory.slide_ids},
    )
    return inventory.pk


def record_run_scan(*, actor, target, submission, item, stale, location_id=None):
    """Record one run-bound check, returning (result with Scan key, created).

    The run service owns the signed selection and the locks on actor, submission,
    optional locations, material and run. It rechecks the selection after those locks
    and links the scan to its own expected row in this transaction. A retry sees its
    own match before the membership and custody changes that the match made.
    """
    if not connection.in_atomic_block:
        raise RuntimeError("Record a run scan inside the transaction of its run.")
    require_scanner(actor, target.station)
    if (
        (target.station, target.kind)
        not in (
            (Station.PROCESSING, Kind.BLOCK),
            (Station.STAINING, Kind.SLIDE),
        )
        or submission.confirmed is not None
        or submission.inventory is not None
    ):
        raise ValidationError(submissions.INVALID)
    retry = _retry(actor, submission, item, location_id)
    if retry:
        if retry.material != submission.material:
            raise ValidationError(submissions.INVALID)
        return retry, False
    placement = None
    if location_id is not None:
        placement = custody_station.placement(location_id, submission)
    if stale or (location_id is not None and not placement):
        outcome = Outcome.STALE
    elif item is None:
        outcome = Outcome.UNKNOWN
    elif (item.case_id, item.kind, item.pk) != (target.case_id, target.kind, target.item_id):
        outcome = Outcome.MISMATCH
    elif placement and submission.heads != evidence.station_heads([item]):
        outcome = Outcome.STALE
    else:
        outcome = Outcome.MATCHED
    return _record(actor, target, submission, item, outcome, location_id, placement), True
