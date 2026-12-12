"""Record a run and the laboratory's reported statuses, never changing a prior result.

Hold the actor, submission and optional locations first. Then lock each case in key order with
its parts in sequence, blocks by key, slides by key, and the run last. A completed run acts on
every counted slide together. Abandonment closes only the run, preserving every observation.
"""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, replace

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.selectors import case_records
from cases.services import lock_case_parts
from catalog.revisions import frozen
from core.audit import record_event
from core.concurrency import at_read_committed
from custody import station as custody_station
from custody.material import valid_id
from custody.selectors import Place
from histology.checking import _record_stained_locked
from histology.models import Block, Slide, slide_code
from requisitions.status import require_material
from stations.identifiers import Item, resolve
from stations.models import Kind, Outcome, Station
from stations.services import record_run_scan
from stations.submissions import Selection

from . import evidence, selectors
from .models import Attempt, Expected, Member, Result, Run
from .permissions import require_stainer

STARTED = "stain_runs.started"
ATTEMPTED = "stain_runs.scanned"
COUNTED = "stain_runs.counted"
ENDED = "stain_runs.ended"
ABANDONED = "stain_runs.abandoned"
SUBMISSION_LOCK = 19612
CLOSED = "This stain run has ended. Review the recorded slides."


@dataclass(frozen=True)
class Observation:
    outcome: Outcome
    item: Item | None
    expected_id: int
    identifier: str
    already: bool
    scan_id: int
    operator: str
    verified_at: Place | None


@contextmanager
def _ordered_time():
    try:
        yield
    except IntegrityError as exc:
        details = getattr(exc.__cause__, "diag", None)
        if getattr(details, "constraint_name", None) != "stain_runs_time_order":
            raise
        raise ValidationError(
            "The server clock is behind a recorded time. Nothing was saved. "
            "Try again when the clock has caught up.",
            code="time_order",
        ) from None


def _hold(actor, token, operation, *keys):
    if not at_read_committed():
        raise ValidationError("Stain runs require READ COMMITTED isolation.")
    current = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if current is None:
        raise PermissionDenied
    require_stainer(current)
    submission = evidence.read(current, token, operation, *keys)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)", [SUBMISSION_LOCK, submission.pk.int % (2**31)]
        )
    return current, submission


def _lock_slides(user, keys, *, require_open=None):
    """Recheck permanent ancestry under lock. Unscanned rows of a run can be historical."""
    slides = Slide.objects.filter(pk__in=keys, part__case_id__in=case_records(user)).order_by("pk")
    links = list(slides.values_list("pk", "block_id", "part_id", "part__case_id"))
    if len(links) != len(keys):
        raise ValidationError(evidence.CHANGED)
    parts = defaultdict(set)
    blocks = set()
    for _, block, part, case in links:
        parts[case].add(part)
        if block is not None:
            blocks.add(block)
    for case in sorted(parts):
        lock_case_parts(
            actor=user,
            case_id=case,
            part_ids=parts[case],
            open_only=require_open is None or case in require_open,
        )
    list(Block.objects.filter(pk__in=blocks).order_by("pk").select_for_update().values_list("pk"))
    locked = list(
        slides.select_related("block", "part")
        .only(
            *(field.name for field in Slide._meta.concrete_fields),
            "part__case_id",
            "part__designator",
            "block__number",
        )
        .select_for_update(of=("self",))
    )
    if [(s.pk, s.block_id, s.part_id, s.part.case_id) for s in locked] != links:
        raise ValidationError(evidence.CHANGED)
    require_stainer(user)
    return {slide.pk: slide for slide in locked}


def _require_material(slides):
    """Only new work needs active parts. Requisition holds allow work on existing slides."""
    parts = defaultdict(set)
    for slide in slides:
        parts[slide.part.case_id].add(slide.part_id)
    for case_id, part_ids in parts.items():
        require_material(case_id, part_ids)


def _lock_run(user, run_id, *, require_open=()):
    """A scan as well as a closing decision depends on all displayed memberships.

    Lock every displayed case, even one that since closed. A scan target must still be
    open. An inactive counted slide prevents further matches and ordinary completion.
    """
    roster = Expected.objects.filter(run_id=run_id, case_id__in=case_records(user))
    keys = list(roster.order_by("slide_id").values_list("slide_id", flat=True))
    if not keys:
        raise Run.DoesNotExist
    locked = _lock_slides(user, keys, require_open=require_open)
    run = selectors.run_record(user, run_id, lock=True)
    require_stainer(user)
    if len(keys) != run.expected_count:
        raise Run.DoesNotExist
    return run, locked


@sensitive_variables()
@transaction.atomic
def start(*, actor, stainer, slide_ids, token, fluorescent=None):
    current, submission = _hold(actor, token, "start")
    stainer, keys = evidence.selection(stainer, slide_ids)
    saved = Run.objects.filter(submission_id=submission.pk, actor=current).first()
    if saved:
        previous = saved.roster.filter(case_id__in=case_records(current))
        if (
            saved.stainer != stainer
            or saved.fluorescent is not fluorescent
            or saved.expected_count != len(keys)
            or list(previous.order_by("slide_id").values_list("slide_id", flat=True)) != keys
        ):
            raise ValidationError(evidence.INVALID)
        return saved.pk
    locked = _lock_slides(current, keys)
    _require_material(locked.values())
    reviewed = selectors.review(current, stainer=stainer, slide_ids=keys)
    if submission.material != evidence.start(stainer, reviewed.rows):
        raise ValidationError(evidence.CHANGED)
    evidence.declaration(reviewed.stain, fluorescent)
    run = Run.objects.create(
        actor=current,
        submission_id=submission.pk,
        expected_count=len(keys),
        stainer=stainer,
        stain_revision_id=reviewed.stain_revision_id,
        checksum=reviewed.checksum,
        fluorescent=fluorescent,
    )
    Expected.objects.bulk_create(
        [
            Expected(
                run=run,
                case_id=row.item.case_id,
                part_id=row.part_id,
                block_id=row.block_id,
                slide_id=row.item.pk,
                case_revision=row.revisions[0],
                part_revision=row.revisions[1],
                block_revision=row.revisions[2],
                slide_revision=row.revisions[3],
            )
            for row in reviewed.rows
        ]
    )
    record_event(
        actor=current,
        action=STARTED,
        obj=run,
        after={"expected": len(keys), "revision": run.stain_revision_id},
    )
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
    claim = evidence.station(submission, run_id, expected_id)
    if location_id is not None:
        custody_station.hold_locations(
            expected.case_id, resolve(current, identifier), location_id, claim
        )
    run, locked = _lock_run(current, run_id, require_open=(expected.case_id,))
    retries = Attempt.objects.filter(expected=expected, scan__submission_id=submission.pk)
    if Result.objects.filter(run=run).exists() and not retries.exists():
        raise ValidationError(CLOSED)
    rows, attempts = selectors.ledger(current, run)
    if {row.item.pk for row in rows} != locked.keys():
        raise ValidationError(evidence.CHANGED)
    row = next(row for row in rows if row.expected_id == expected_id)
    if (row.item.case_id, row.part_id, row.block_id, row.stain_revision_id) != (
        expected.case_id,
        expected.part_id,
        expected.block_id,
        run.stain_revision_id,
    ):
        raise ValidationError(evidence.CHANGED)
    eligible = not row.status and not selectors.blocked(rows)
    if eligible:
        require_material(expected.case_id, [expected.part_id])
    target = Selection(Station.STAINING, expected.case_id, Kind.SLIDE, expected.slide_id)
    checked, created = record_run_scan(
        actor=current,
        target=target,
        submission=claim,
        item=resolve(current, identifier),
        stale=not eligible or submission.material != evidence.ledger(run, rows, attempts),
        location_id=location_id,
    )
    if not created:
        if not retries.filter(scan_id=checked.scan_id).exists():
            raise ValidationError(evidence.INVALID)
        if not eligible:
            # Keep the original count, but a retry cannot verify a now-blocked roster.
            checked = replace(checked, outcome=Outcome.STALE, verified_at=None)
    already = checked.outcome == Outcome.MATCHED and row.scan_id not in (None, checked.scan_id)
    if created:
        with _ordered_time():
            attempt = Attempt.objects.create(
                expected=expected, scan_id=checked.scan_id, review_digest=submission.material
            )
        audit = {
            "case": expected.case_id,
            "run": run.pk,
            "slide": expected.slide_id,
            "expected": expected_id,
            "scan": checked.scan_id,
        }
        record_event(actor=current, action=ATTEMPTED, obj=attempt, after=audit)
        if checked.outcome == Outcome.MATCHED and not already:
            member = Member.objects.create(
                expected=expected, attempt=attempt, slide_id=expected.slide_id
            )
            record_event(actor=current, action=COUNTED, obj=member, after=audit)
    return Observation(
        checked.outcome,
        checked.item,
        expected_id,
        row.item.identifier,
        already,
        checked.scan_id,
        checked.operator,
        checked.verified_at,
    )


def _closing(actor, token, run_id, operation, fields):
    current, submission = _hold(actor, token, operation, run_id)
    run, locked = _lock_run(current, run_id)
    ending = operation == "end"
    values = (
        evidence.completion(frozen(run.stain_revision), run.fluorescent, **fields)
        if ending
        else evidence.abandonment(**fields)
    )
    saved = Result.objects.filter(run=run).first()
    if saved:
        if (
            saved.submission_id == submission.pk
            and saved.actor_id == current.pk
            and all(getattr(saved, key) == value for key, value in values.items())
        ):
            return run.pk
        raise ValidationError(CLOSED)
    rows, attempts = selectors.ledger(current, run)
    if (
        {row.item.pk for row in rows} != locked.keys()
        or submission.material != evidence.ledger(run, rows, attempts)
        or selectors.can_finish(rows) != ending
    ):
        raise ValidationError(evidence.CHANGED)
    matches = [row for row in rows if row.scan_id]
    if ending:
        _require_material(locked[row.item.pk] for row in matches)
        fresh = []
        for row in matches:
            slide = locked[row.item.pk]
            if slide.stained_at is None:
                code = slide_code(
                    slide.part.designator, slide.block and slide.block.number, slide.number
                )
                fresh.append((slide, code))
        _record_stained_locked(current, fresh)
    with _ordered_time():
        result = Result.objects.create(
            run=run, actor=current, submission_id=submission.pk, **values
        )
    for case in sorted({row.item.case_id for row in matches}) or [None]:
        details = {"run": run.pk, "outcome": result.outcome}
        if case is not None:
            details["case"] = case
        record_event(
            actor=current, action=ENDED if ending else ABANDONED, obj=result, after=details
        )
    return run.pk


@sensitive_variables()
@transaction.atomic
def end(*, actor, run_id, token, control_reference="", reaction="", positive="", negative=""):
    fields = dict(
        control_reference=control_reference,
        reaction=reaction,
        positive=positive,
        negative=negative,
    )
    return _closing(actor, token, run_id, "end", fields)


@sensitive_variables()
@transaction.atomic
def abandon(*, actor, run_id, token, reason):
    return _closing(actor, token, run_id, "abandon", {"reason": reason})
