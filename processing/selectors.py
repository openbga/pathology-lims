"""Read authorized, ordered cassettes and their actual processing history in batches.

Page callers use one_reading and reading_account. A run's whole roster must be
readable. An ordinary case reader receives only facts about that case's blocks.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime

from django.contrib.postgres.aggregates import BoolOr
from django.core.exceptions import ValidationError
from django.db.models import CharField, Count, Exists, F, OuterRef, Value
from django.db.models.functions import Cast, Coalesce, Concat, NullIf, Trim

from cases.models import Case
from cases.selectors import case_records, open_cases
from cases.status import is_closed, label_of, with_status
from core.signoffs import name_of
from custody import evidence as custody_evidence
from custody.material import valid_id
from custody.models import Location
from histology.models import Block
from referrals import guards
from requisitions.status import rejected_parts
from stations.identifiers import Item, item_for
from stations.models import Outcome

from . import evidence
from .models import Attempt, Embedding, Expected, Member, Run
from .permissions import can_process, require_processor


@dataclass(frozen=True)
class Visit:
    run_id: int
    started_at: datetime
    ended_at: datetime | None
    scanned_at: datetime
    scanned_by: str


@dataclass(frozen=True)
class Row:
    item: Item
    part_id: int
    revisions: tuple
    status: str
    other_runs: tuple[Visit, ...]
    embedded_at: datetime | None
    embedded_by: str
    expected_id: int | None = None
    scan_id: int | None = None
    scanned_at: datetime | None = None
    scanned_by: str = ""
    repeats: int = 0
    token: str = ""
    embed_token: str = ""


@dataclass(frozen=True)
class Review:
    processor: str
    program: str
    rows: tuple[Row, ...]
    token: str


@dataclass(frozen=True)
class Observation:
    scan_id: int
    expected_id: int
    identifier: str
    actor: str
    scanned_at: datetime
    outcome: Outcome
    already: bool


@dataclass(frozen=True)
class Workspace:
    pk: int
    processor: str
    program: str
    started_at: datetime
    operator: str
    ended_at: datetime | None
    ended_by: str
    rows: tuple[Row, ...]
    expected: int
    counted: int
    missing: int
    repeated: int
    is_demonstration: bool
    next_id: int | None
    end_token: str
    locations: tuple[Location, ...]
    attempts: tuple[Observation, ...]


def _part_rejected():
    return Exists(rejected_parts(OuterRef("part__case_id")).filter(part_id=OuterRef("part_id")))


def eligible_blocks(user):
    """Common work scope for choices and the locked eligibility check."""
    require_processor(user)
    return Block.objects.filter(
        ~_part_rejected(),
        ~guards.is_out("block"),
        part__case_id__in=open_cases(user),
        withdrawn_at=None,
        received=False,
    )


def available(user):
    return (
        eligible_blocks(user)
        .annotate(
            identifier=Concat(
                "part__case__number",
                Value("-"),
                "part__designator",
                Cast("number", CharField()),
                output_field=CharField(),
            ),
            is_demonstration=F("part__case__is_demonstration"),
        )
        .only("pk", "number")
        .order_by("part__case__number", "part__sequence", "number")
    )


def _runs(user):
    require_processor(user)
    outside = Expected.objects.filter(run_id=OuterRef("pk")).exclude(case_id__in=case_records(user))
    return Run.objects.filter(~Exists(outside))


def runs(user):
    """One row per run, regardless of repeats, attempts and membership in other runs."""
    full_name = Trim(Concat("actor__first_name", Value(" "), "actor__last_name"))
    return (
        _runs(user)
        .annotate(
            operator=Coalesce(NullIf(full_name, Value("")), F("actor__username")),
            ended_at=F("end__ended_at"),
            expected=F("expected_count"),
            counted=Count("roster__member"),
            missing=F("expected_count") - F("counted"),
            is_demonstration=BoolOr("roster__case__is_demonstration"),
        )
        .values(
            "pk",
            "processor",
            "program",
            "started_at",
            "operator",
            "ended_at",
            "expected",
            "counted",
            "missing",
            "is_demonstration",
        )
        .order_by("-started_at", "-pk")
    )


def run_record(user, run_id, *, lock=False):
    scope = _runs(user)
    if not valid_id(run_id):
        raise Run.DoesNotExist
    if lock:
        return scope.select_for_update(of=("self",)).get(pk=run_id)
    return (
        scope.select_related("actor", "end__actor")
        .only(
            "processor",
            "program",
            "started_at",
            "expected_count",
            "actor__first_name",
            "actor__last_name",
            "actor__username",
            "end__ended_at",
            "end__actor__first_name",
            "end__actor__last_name",
            "end__actor__username",
        )
        .get(pk=run_id)
    )


def _other_members(block_ids, run_id):
    return (
        Member.objects.filter(expected__block_id__in=block_ids)
        .exclude(expected__run_id=run_id)
        .order_by("-pk")
    )


def _visits(block_ids, run_id):
    history = defaultdict(list)
    matches = (
        _other_members(block_ids, run_id)
        .select_related("expected__run__end", "attempt__scan__actor")
        .only(
            "expected__block_id",
            "expected__run__started_at",
            "expected__run__end__ended_at",
            "attempt__scan__scanned_at",
            "attempt__scan__actor__first_name",
            "attempt__scan__actor__last_name",
            "attempt__scan__actor__username",
        )
    )
    for match in matches:
        run = match.expected.run
        scan = match.attempt.scan
        end = getattr(run, "end", None)
        history[match.expected.block_id].append(
            Visit(
                run.pk, run.started_at, end and end.ended_at, scan.scanned_at, name_of(scan.actor)
            )
        )
    return history


def _rows(user, blocks, *, run_id=None, embedding=False):
    """The caller supplies a narrowed queryset. Reapply record scope on the history read."""
    scope = case_records(user)
    selected = list(
        blocks.filter(part__case_id__in=scope, received=False)
        .annotate(part_rejected=_part_rejected(), out=guards.is_out("block"))
        .select_related("part")
        .only(
            "number",
            "revision",
            "withdrawn_at",
            "part__designator",
            "part__case_id",
            "part__revision",
        )
        .order_by("part__case__number", "part__sequence", "number")
    )
    cases = {
        case.pk: case
        for case in with_status(
            scope.filter(pk__in={b.part.case_id for b in selected})
        ).values_list(
            "pk",
            "number",
            "revision",
            "patient_id",
            "is_demonstration",
            "cancelled_at",
            "status",
            named=True,
        )
    }
    keys = [b.pk for b in selected]
    embeddings = {
        entry.block_id: entry
        for entry in Embedding.objects.filter(block_id__in=keys)
        .select_related("actor")
        .only("block_id", "embedded_at", "actor__first_name", "actor__last_name", "actor__username")
    }
    history = _visits(keys, run_id)
    allow = embedding and can_process(user)
    rows = []
    for block in selected:
        case = cases[block.part.case_id]
        status = label_of(case.status) if is_closed(case.status) else ""
        if block.is_withdrawn:
            status = "Withdrawn"
        if block.part_rejected:
            status = f"{status} · Part rejected" if status else "Part rejected"
        if block.out:
            status = status or guards.OUT
        saved = embeddings.get(block.pk)
        row = Row(
            item_for(case, block.part, block),
            block.part_id,
            (case.revision, block.part.revision, block.revision),
            status,
            tuple(history[block.pk]),
            saved and saved.embedded_at,
            name_of(saved.actor) if saved else "",
        )
        if allow and not status and not saved:
            token = evidence.issue(
                user, "embed", case.pk, block.pk, material=evidence.embedding(row)
            )
            row = replace(row, embed_token=token)
        rows.append(row)
    return tuple(rows)


def block_row(user, case_id, block_id):
    rows = _rows(user, Block.objects.filter(pk=block_id, part__case_id=case_id))
    if not rows:
        raise Case.DoesNotExist
    return rows[0]


def case_blocks(user, case_id):
    records = case_records(user)
    if not valid_id(case_id) or not records.filter(pk=case_id).exists():
        raise Case.DoesNotExist
    blocks = Block.objects.filter(part__case_id=case_id)
    return {row.item.pk: row for row in _rows(user, blocks, embedding=True)}


def case_panel(user, facts):
    return tuple(case_blocks(user, facts.pk).values())


def reviewed_rows(user, block_ids):
    """Current facts for previously selected cassettes still readable by this operator."""
    require_processor(user)
    return _rows(user, Block.objects.filter(pk__in=block_ids))


def review(user, *, processor, program, block_ids):
    require_processor(user)
    processor, program, keys = evidence.selection(processor, program, block_ids)
    rows = _rows(user, eligible_blocks(user).filter(pk__in=keys))
    if len(rows) != len(keys) or any(row.status for row in rows):
        raise ValidationError({"block_ids": "Choose active cassettes on open cases."})
    token = evidence.issue(user, "start", material=evidence.start(processor, program, rows))
    return Review(processor, program, rows, token)


def ledger(user, run_id, *, expected_id=None, embedding=False):
    """The same reading supplies the run page, its end review and the selected scan row."""
    require_processor(user)
    wanted = Expected.objects.filter(run_id=run_id, case_id__in=case_records(user))
    if expected_id is not None:
        wanted = wanted.filter(pk=expected_id)
    selected = dict(wanted.values_list("block_id", "pk"))
    rows = _rows(user, Block.objects.filter(pk__in=selected), run_id=run_id, embedding=embedding)
    if not rows or len(rows) != len(selected):
        raise Run.DoesNotExist
    labels = {selected[row.item.pk]: row.item.identifier for row in rows}
    entries = (
        Attempt.objects.filter(expected_id__in=labels)
        .select_related("scan__actor", "expected__member")
        .only(
            "expected__member__attempt_id",
            "scan__scanned_at",
            "scan__outcome",
            "scan__actor__first_name",
            "scan__actor__last_name",
            "scan__actor__username",
        )
        .order_by("-pk")
    )
    attempts = []
    repeats = Counter()
    counted = {}
    for entry in entries:
        scan = entry.scan
        key = entry.expected_id
        matched = scan.outcome == Outcome.MATCHED
        already = matched and entry.expected.member.attempt_id != entry.pk
        observation = Observation(
            scan.pk,
            key,
            labels[key],
            name_of(scan.actor),
            scan.scanned_at,
            Outcome(scan.outcome),
            already,
        )
        if already:
            repeats[key] += 1
        elif matched:
            counted[key] = observation
        attempts.append(observation)
    result = []
    for row in rows:
        key = selected[row.item.pk]
        first = counted.get(key)
        result.append(
            replace(
                row,
                expected_id=key,
                scan_id=first and first.scan_id,
                scanned_at=first and first.scanned_at,
                scanned_by=first.actor if first else "",
                repeats=repeats[key],
            )
        )
    return tuple(result), tuple(attempts)


def closing_state(user, run):
    """Under the run lock, reread just the reviewed keys. No case details are needed."""
    require_processor(user)
    expected = list(
        Expected.objects.filter(run=run, case_id__in=case_records(user)).values_list(
            "pk", "block_id", "member__attempt__scan_id"
        )
    )
    if len(expected) != run.expected_count:
        raise Run.DoesNotExist
    others = defaultdict(list)
    matches = _other_members([block for _, block, _ in expected], run.pk)
    for block, pk, ended in matches.values_list(
        "expected__block_id", "expected__run_id", "expected__run__end__pk"
    ):
        others[block].append((pk, ended is not None))
    roster = [(key, scan, others[block]) for key, block, scan in expected]
    attempts = Attempt.objects.filter(expected__run=run).values_list("scan_id", flat=True)
    return evidence.end(roster, attempts), sum(scan is not None for _, _, scan in expected)


def workspace(user, *, run_id):
    run = run_record(user, run_id)
    rows, attempts = ledger(user, run_id, embedding=True)
    finish = getattr(run, "end", None)
    places = ()
    token = ""
    if not finish:
        roster = [
            (row.expected_id, row.scan_id, [(r.run_id, bool(r.ended_at)) for r in row.other_runs])
            for row in rows
        ]
        reviewed = evidence.end(roster, (entry.scan_id for entry in attempts))
        token = evidence.issue(user, "end", run_id, material=reviewed)
        items = [row.item for row in rows if not row.status]
        places = custody_evidence.offered(internal=True) if items else ()
        choices = custody_evidence.options(places) if places else ""
        heads = custody_evidence.individual_heads(items) if places else {}
        rows = tuple(
            row
            if row.status
            else replace(
                row,
                token=evidence.issue(
                    user,
                    "scan",
                    run_id,
                    row.expected_id,
                    material=evidence.material(row),
                    locations=choices,
                    heads=heads.get(row.item.pk, ""),
                ),
            )
            for row in rows
        )
    counted = sum(row.scan_id is not None for row in rows)
    return Workspace(
        run.pk,
        run.processor,
        run.program,
        run.started_at,
        name_of(run.actor),
        finish and finish.ended_at,
        name_of(finish.actor) if finish else "",
        rows,
        len(rows),
        counted,
        len(rows) - counted,
        sum(bool(row.scan_id and row.other_runs) for row in rows),
        any(row.item.is_demonstration for row in rows),
        next((row.expected_id for row in rows if row.token and not row.scan_id), None),
        token,
        places,
        attempts,
    )
