"""Processing history with one explicit selection and one transaction per action.

Lock actor, submission and any selected locations, then the cases by id (parts in
sequence), blocks by id and finally the run. Sealing a ledger only takes its run
lock. It never acquires a case lock or changes the work on a case.
"""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.models import Case
from cases.selectors import case_records
from cases.services import lock_case_parts
from core.audit import record_event
from core.concurrency import at_read_committed
from core.signoffs import name_of
from custody import station as custody_station
from custody.material import valid_id
from custody.selectors import Place
from histology.models import Block
from requisitions.status import require_material
from stations.identifiers import Item, resolve
from stations.models import Kind, Outcome, Station
from stations.services import record_run_scan
from stations.submissions import Selection

from . import evidence, selectors
from .models import Attempt, Embedding, End, Expected, Member, Run
from .permissions import require_processor

STARTED = "processing.started"
ATTEMPTED = "processing.scanned"
COUNTED = "processing.counted"
ENDED = "processing.ended"
EMBEDDED = "processing.embedded"
SUBMISSION_LOCK = 19611


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    item: Item | None
    expected_id: int
    identifier: str
    already: bool
    scan_id: int
    operator: str
    verified_at: Place | None


@dataclass(frozen=True)
class Attribution:
    embedded_at: datetime
    embedded_by: str
    already: bool


@contextmanager
def _ordered_time():
    # A custody observation can inherit a later time from preceding handling if
    # the database clock moved back. Never present an uncommitted scan or end.
    try:
        yield
    except IntegrityError as exc:
        details = getattr(exc.__cause__, "diag", None)
        if getattr(details, "constraint_name", None) != "processing_time_order":
            raise
        raise ValidationError(
            "The server clock is behind a recorded time. Nothing was saved. "
            "Try again when the clock has caught up.",
            code="time_order",
        ) from None


def _hold(actor, token, operation, *keys):
    if not at_read_committed():
        raise ValidationError("Processing records require READ COMMITTED isolation.")
    current = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if current is None:
        raise PermissionDenied
    require_processor(current)
    submission = evidence.read(current, token, operation, *keys)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)", [SUBMISSION_LOCK, submission.pk.int % (2**31)]
        )
    return current, submission


def _lock_blocks(user, block_ids, *, case_id=None):
    """Derive lock order from permanent keys. Recheck ancestry after the waits."""
    scope = case_records(user)
    if case_id is not None:
        scope = scope.filter(pk=case_id)
    blocks = Block.objects.filter(pk__in=block_ids, part__case_id__in=scope)
    links = list(blocks.order_by("pk").values_list("pk", "part_id", "part__case_id"))
    if len(links) != len(block_ids):
        if case_id is not None:
            raise Case.DoesNotExist
        raise ValidationError(evidence.CHANGED)
    parts = defaultdict(set)
    for _, part, case in links:
        parts[case].add(part)
    for case in sorted(parts):
        lock_case_parts(actor=user, case_id=case, part_ids=parts[case])
    locked = blocks.select_for_update(of=("self",)).order_by("pk")
    if list(locked.values_list("pk", "part_id", "part__case_id")) != links:
        raise ValidationError(evidence.CHANGED)
    require_processor(user)
    return parts


@sensitive_variables()
@transaction.atomic
def start(*, actor, processor, program, block_ids, token):
    current, submission = _hold(actor, token, "start")
    processor, program, keys = evidence.selection(processor, program, block_ids)
    saved = Run.objects.filter(submission_id=submission.pk, actor=current).first()
    if saved:
        previous = saved.roster.filter(case_id__in=case_records(current))
        if (saved.processor, saved.program, saved.expected_count) != (
            processor,
            program,
            len(keys),
        ) or list(previous.order_by("block_id").values_list("block_id", flat=True)) != keys:
            raise ValidationError(evidence.INVALID)
        return saved.pk
    for case_id, part_ids in _lock_blocks(current, keys).items():
        require_material(case_id, part_ids)
    selection = selectors.review(current, processor=processor, program=program, block_ids=keys)
    if submission.material != evidence.start(processor, program, selection.rows):
        raise ValidationError(evidence.CHANGED)
    run = Run.objects.create(
        processor=processor,
        program=program,
        actor=current,
        submission_id=submission.pk,
        expected_count=len(keys),
    )
    Expected.objects.bulk_create(
        [
            Expected(
                run=run,
                case_id=row.item.case_id,
                part_id=row.part_id,
                block_id=row.item.pk,
                case_revision=row.revisions[0],
                part_revision=row.revisions[1],
                block_revision=row.revisions[2],
            )
            for row in selection.rows
        ]
    )
    record_event(actor=current, action=STARTED, obj=run, after={"expected": len(keys)})
    return run.pk


@sensitive_variables()
@transaction.atomic
def scan(*, actor, run_id, expected_id, token, identifier, location_id=None):
    current, submission = _hold(actor, token, "scan", run_id, expected_id)
    expected = Expected.objects.filter(
        pk=expected_id, run_id=run_id, case_id__in=case_records(current)
    ).first()
    if not expected:
        raise Run.DoesNotExist
    if location_id is not None:
        custody_station.hold_locations(
            expected.case_id, resolve(current, identifier), location_id, submission
        )
    _lock_blocks(current, [expected.block_id], case_id=expected.case_id)
    run = selectors.run_record(current, run_id, lock=True)
    require_processor(current)
    retries = Attempt.objects.filter(expected=expected, scan__submission_id=submission.pk)
    if End.objects.filter(run=run).exists() and not retries.exists():
        raise ValidationError("This processing run has ended. Review the recorded cassettes.")
    rows, _ = selectors.ledger(current, run_id, expected_id=expected_id)
    row = rows[0]
    if (row.item.case_id, row.part_id, row.item.pk) != (
        expected.case_id,
        expected.part_id,
        expected.block_id,
    ):
        raise ValidationError(evidence.CHANGED)
    eligible = not row.status and selectors.eligible_blocks(current).filter(pk=row.item.pk).exists()
    # A hold permits processing. A rejected row can only record a stale observation.
    if eligible:
        require_material(expected.case_id, [row.part_id])
    target = Selection(Station.PROCESSING, expected.case_id, Kind.BLOCK, expected.block_id)
    checked, created = record_run_scan(
        actor=current,
        target=target,
        submission=submission,
        item=resolve(current, identifier),
        stale=not eligible or submission.material != evidence.material(row),
        location_id=location_id,
    )
    if not created:
        if not retries.filter(scan_id=checked.scan_id).exists():
            raise ValidationError(evidence.INVALID)
        if not eligible:
            # A retry preserves its original count but cannot verify inactive material.
            checked = replace(checked, outcome=Outcome.STALE, verified_at=None)
    already = checked.outcome == Outcome.MATCHED and row.scan_id not in (None, checked.scan_id)
    if created:
        with _ordered_time():
            attempt = Attempt.objects.create(expected=expected, scan_id=checked.scan_id)
        audit = {
            "case": expected.case_id,
            "run": run.pk,
            "block": expected.block_id,
            "expected": expected_id,
            "scan": checked.scan_id,
        }
        record_event(actor=current, action=ATTEMPTED, obj=attempt, after=audit)
        if checked.outcome == Outcome.MATCHED and not already:
            member = Member.objects.create(expected=expected, attempt=attempt)
            record_event(actor=current, action=COUNTED, obj=member, after=audit)
    return Result(
        checked.outcome,
        checked.item,
        expected_id,
        row.item.identifier,
        already,
        checked.scan_id,
        checked.operator,
        checked.verified_at,
    )


@transaction.atomic
def end(*, actor, run_id, token):
    current, submission = _hold(actor, token, "end", run_id)
    run = selectors.run_record(current, run_id, lock=True)
    require_processor(current)
    finished = End.objects.filter(run=run).first()
    if finished:
        if finished.submission_id == submission.pk and finished.actor_id == current.pk:
            return run.pk
        raise ValidationError("This processing run has already ended.")
    reviewed, counted = selectors.closing_state(current, run)
    if submission.material != reviewed:
        raise ValidationError(evidence.CHANGED)
    with _ordered_time():
        finish = End.objects.create(run=run, actor=current, submission_id=submission.pk)
    record_event(
        actor=current,
        action=ENDED,
        obj=finish,
        after={
            "run": run.pk,
            "expected": run.expected_count,
            "counted": counted,
        },
    )
    return run.pk


@transaction.atomic
def embed(*, actor, case_id, block_id, token):
    current, submission = _hold(actor, token, "embed", case_id, block_id)
    _lock_blocks(current, [block_id], case_id=case_id)
    row = selectors.block_row(current, case_id, block_id)
    if row.embedded_at:
        return Attribution(row.embedded_at, row.embedded_by, True)
    require_material(case_id, [row.part_id])
    if (
        row.status
        or submission.material != evidence.embedding(row)
        or not selectors.eligible_blocks(current).filter(pk=block_id).exists()
    ):
        raise ValidationError(evidence.CHANGED)
    saved = Embedding.objects.create(
        case_id=case_id, block_id=block_id, actor=current, submission_id=submission.pk
    )
    record_event(
        actor=current, action=EMBEDDED, obj=saved, after={"case": case_id, "block": block_id}
    )
    return Attribution(saved.embedded_at, name_of(current), False)
