"""Run pages are for bench operators. A case reader sees that case's slide history only.

Render pages under one_reading with reading_account. Services reuse the same projections under
their locks. Only the temporary station Item carries the case key needed to note an access.
"""

from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime

from django.contrib.postgres.aggregates import BoolOr
from django.core.exceptions import ValidationError
from django.db.models import CharField, Count, Exists, F, OuterRef, Q, Subquery, Value
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Coalesce, Concat, NullIf, Trim

from cases.models import Case
from cases.selectors import case_records, open_cases
from cases.status import is_closed, label_of, with_status
from catalog.revisions import FrozenStain, frozen
from consultations import return_guards
from core.signoffs import name_of
from custody import evidence as custody_evidence
from custody.material import valid_id
from custody.models import Location
from histology.models import Slide
from referrals import guards
from stations.identifiers import Item, item_for
from stations.models import Outcome as ScanOutcome

from . import evidence, lots
from .eligibility import (
    FAILED,
    Control,
    control,
    histories,
    latest_member,
    part_rejected,
    supported,
)
from .models import Attempt, Expected, Lot, Member, Outcome, Reaction, Run
from .permissions import require_stainer


@dataclass(frozen=True)
class Row:
    item: Item
    part_id: int
    block_id: int | None
    revisions: tuple
    stain_revision_id: int
    checksum: str
    stain: FrozenStain
    status: str
    control: Control
    expected_id: int | None = None
    scan_id: int | None = None
    scanned_at: datetime | None = None
    scanned_by: str = ""
    repeats: int = 0
    token: str = ""


@dataclass(frozen=True)
class Review:
    stainer: str
    stain: FrozenStain
    stain_revision_id: int
    checksum: str
    asks_fluorescent: bool
    rows: tuple[Row, ...]
    token: str


@dataclass(frozen=True)
class Observation:
    scan_id: int
    expected_id: int
    identifier: str
    actor: str
    scanned_at: datetime
    outcome: ScanOutcome
    already: bool


@dataclass(frozen=True)
class LotEntry:
    """A lot as recorded, corrected or removed, with who did it and why."""

    lot: Lot
    action: str
    changes: tuple
    expired: bool
    current: bool


@dataclass(frozen=True)
class Workspace:
    pk: int
    stainer: str
    stain: FrozenStain
    stain_revision_id: int
    checksum: str
    fluorescent: bool | None
    paired: bool
    started_at: datetime
    operator: str
    ended_at: datetime | None
    ended_by: str
    outcome: Outcome | str
    control_reference: str
    reaction: Reaction | str
    positive: Reaction | str
    negative: Reaction | str
    reason: str
    rows: tuple[Row, ...]
    expected: int
    counted: int
    missing: int
    is_demonstration: bool
    next_id: int | None
    end_token: str
    abandon_token: str
    locations: tuple[Location, ...]
    attempts: tuple[Observation, ...]
    lot_entries: tuple[LotEntry, ...]

    @property
    def lots(self):
        return [entry for entry in self.lot_entries if entry.current]


def _identifier(slide=""):
    return Concat(
        slide + "part__case__number",
        Value("-"),
        slide + "part__designator",
        Cast(slide + "block__number", CharField()),
        Value("-"),
        Cast(slide + "number", CharField()),
        output_field=CharField(),
    )


def _active(user):
    require_stainer(user)
    return Slide.objects.filter(
        supported(),
        ~part_rejected(),
        ~return_guards.is_returned("slide"),
        part__case_id__in=open_cases(user),
        checked_at=None,
        rejected_at=None,
        block__withdrawn_at=None,
    )


def available(user):
    """Plans never reserve slides. A first match does, until the ledger closes."""
    busy = Member.objects.filter(slide_id=OuterRef("pk"), expected__run__result__isnull=True)
    return (
        _active(user)
        .exclude(Exists(busy))
        .exclude(guards.is_out("slide"))
        .annotate(identifier=_identifier(), is_demonstration=F("part__case__is_demonstration"))
        .select_related("stain_revision")
        .only(
            "pk",
            "number",
            "stain_revision__data",
            "stain_revision__data_sha256",
            "stain_revision__sequence",
        )
        .order_by(
            "part__case__number",
            "part__sequence",
            F("block__number").asc(nulls_first=True),
            "number",
        )
    )


def to_repeat(user):
    """One failed effective membership per active slide, also used by the dashboard."""
    visit = "stain_visits__expected__run__"
    return (
        _active(user)
        .filter(
            stain_visits__pk=Subquery(latest_member().values("pk")[:1]),
            stain_visits__expected__run__result__outcome__in=FAILED,
        )
        .values("pk")
        .annotate(
            run_id=F(visit + "pk"),
            out=guards.is_out("slide"),
            case_id=F("part__case_id"),
            case_number=F("part__case__number"),
            identifier=_identifier(),
            is_demonstration=F("part__case__is_demonstration"),
            stainer=F(visit + "stainer"),
            stain_code=KeyTextTransform("code", "stain_revision__data__stain"),
            revision=F("stain_revision__sequence"),
            **{
                name: F(visit + "result__" + name)
                for name in (
                    "control_reference",
                    "reaction",
                    "positive",
                    "negative",
                    "outcome",
                    "ended_at",
                )
            },
        )
        .order_by("ended_at", "pk")
    )


def _runs(user):
    require_stainer(user)
    outside = Expected.objects.filter(run_id=OuterRef("pk")).exclude(case_id__in=case_records(user))
    return Run.objects.filter(~Exists(outside))


def readable_run_ids(user, run_ids):
    """The disclosed run links that the operator can follow, checked for the whole roster."""
    return set(_runs(user).filter(pk__in=run_ids).values_list("pk", flat=True))


def runs(user):
    full_name = Trim(Concat("actor__first_name", Value(" "), "actor__last_name"))
    return (
        _runs(user)
        .annotate(
            operator=Coalesce(NullIf(full_name, Value("")), F("actor__username")),
            stain_code=KeyTextTransform("code", "stain_revision__data__stain"),
            stain_name=KeyTextTransform("name", "stain_revision__data__stain"),
            revision=F("stain_revision__sequence"),
            ended_at=F("result__ended_at"),
            outcome=Coalesce("result__outcome", Value("")),
            expected=F("expected_count"),
            counted=Count("roster__member"),
            missing=F("expected_count") - F("counted"),
            is_demonstration=BoolOr("roster__case__is_demonstration"),
        )
        .values(
            "pk",
            "stainer",
            "stain_code",
            "stain_name",
            "revision",
            "started_at",
            "operator",
            "ended_at",
            "outcome",
            "expected",
            "counted",
            "missing",
            "is_demonstration",
        )
        .order_by("-started_at", "-pk")
    )


def lot_uses(user):
    """Every current lot on the runs this operator can open, one row for each run."""
    counted = Q(run__roster__member__isnull=False)
    return (
        lots.current()
        .filter(run__in=_runs(user))
        .annotate(
            started_at=F("run__started_at"),
            stain_code=KeyTextTransform("code", "run__stain_revision__data__stain"),
            outcome=Coalesce("run__result__outcome", Value("")),
            counted=Count("run__roster", filter=counted),
            cases=Count("run__roster__case", filter=counted, distinct=True),
            is_demonstration=BoolOr("run__roster__case__is_demonstration"),
        )
        .values(
            "pk",
            "run_id",
            "name",
            "manufacturer",
            "lot_number",
            "expires_on",
            "started_at",
            "stain_code",
            "outcome",
            "counted",
            "cases",
            "is_demonstration",
        )
        .order_by("-started_at", "-pk")
    )


def lot_record(user, lot_id):
    """A current lot of a run this operator can open."""
    require_stainer(user)
    if not valid_id(lot_id):
        raise Lot.DoesNotExist
    return lots.current().get(pk=lot_id, run__in=_runs(user))


def lot_slides(user, lot):
    """The slides counted on every run that used this material and lot, signed cases included.

    A slide appears once for each such run. Another case on the same run never hides a slide the
    reader may see. Uncounted slides received no result from the run and are left out.
    """
    require_stainer(user)
    run = "expected__run__"
    return (
        Member.objects.filter(
            expected__run__lots__in=lots.same_lot(lot), expected__case_id__in=case_records(user)
        )
        .annotate(
            run_id=F(run + "pk"),
            case_id=F("expected__case_id"),
            case_number=F("expected__case__number"),
            identifier=_identifier("slide__"),
            is_demonstration=F("expected__case__is_demonstration"),
            stain_code=KeyTextTransform("code", run + "stain_revision__data__stain"),
            started_at=F(run + "started_at"),
            outcome=Coalesce(run + "result__outcome", Value("")),
            manufacturer=F(run + "lots__manufacturer"),
            expires_on=F(run + "lots__expires_on"),
        )
        .values(
            "pk",
            "slide_id",
            "run_id",
            "case_id",
            "case_number",
            "identifier",
            "is_demonstration",
            "stain_code",
            "started_at",
            "outcome",
            "manufacturer",
            "expires_on",
        )
        .order_by("case_number", "identifier", "pk")
    )


def case_statuses(user, case_ids):
    return dict(with_status(case_records(user).filter(pk__in=case_ids)).values_list("pk", "status"))


def _lot_entries(run):
    entries = []
    for lot in (
        Lot.objects.filter(run=run)
        .select_related("actor", "replaces", "replacement")
        .order_by("pk")
    ):
        changes = ()
        if lot.removed:
            action = "Lot removed"
        elif lot.replaces is None:
            action = "Lot recorded"
        else:
            action = "Lot corrected"
            changes = tuple(
                (label, getattr(lot.replaces, field), getattr(lot, field))
                for label, field in (
                    ("Material", "name"),
                    ("Manufacturer", "manufacturer"),
                    ("Lot number", "lot_number"),
                    ("Expiry date", "expires_on"),
                )
                if getattr(lot.replaces, field) != getattr(lot, field)
            )
        entries.append(
            LotEntry(
                lot,
                action,
                tuple(
                    (label, *(v.isoformat() if hasattr(v, "isoformat") else v for v in values))
                    for label, *values in changes
                ),
                lots.expired(lot.expires_on, run.started_at),
                not lot.removed and not hasattr(lot, "replacement"),
            )
        )
    return tuple(entries)


def run_record(user, run_id, *, lock=False):
    scope = _runs(user)
    if not valid_id(run_id):
        raise Run.DoesNotExist
    if lock:
        return scope.select_for_update(of=("self",)).get(pk=run_id)
    return (
        scope.select_related("actor", "stain_revision", "result__actor")
        .only(
            "stainer",
            "checksum",
            "started_at",
            "expected_count",
            "fluorescent",
            "stain_revision__data",
            "stain_revision__sequence",
            "actor__first_name",
            "actor__last_name",
            "actor__username",
            "result__ended_at",
            "result__outcome",
            "result__control_reference",
            "result__reaction",
            "result__positive",
            "result__negative",
            "result__reason",
            "result__actor__first_name",
            "result__actor__last_name",
            "result__actor__username",
        )
        .get(pk=run_id)
    )


def case_controls(user, case_id):
    """No case access key or neighboring case rows leave this read."""
    scope = case_records(user)
    if not valid_id(case_id) or not scope.filter(pk=case_id).exists():
        raise Case.DoesNotExist
    return controls_for_slides(user, Slide.objects.filter(part__case_id=case_id))


def controls_for_slides(user, slides):
    """Read frozen control rules and history for the readable slides of a list, in batches."""
    slides = list(
        slides.filter(part__case_id__in=case_records(user), stain_revision__isnull=False)
        .select_related("stain_revision")
        .only("pk", "stain_revision__data", "stain_revision__sequence")
        .annotate(
            active=Q(
                ~part_rejected(),
                ~guards.is_out("slide"),
                ~return_guards.is_returned("slide"),
                part__case_id__in=open_cases(user),
                checked_at=None,
                rejected_at=None,
                block__withdrawn_at=None,
            )
        )
    )
    history = histories(user, [slide.pk for slide in slides])
    return {
        slide.pk: control(frozen(slide.stain_revision), history[slide.pk], active=slide.active)
        for slide in slides
    }


def _rows(user, slides, *, run_id=None):
    """Batch-load only identifiers, revisions and actual membership history."""
    scope = case_records(user)
    selected = list(
        slides.filter(part__case_id__in=scope)
        .annotate(
            part_rejected=part_rejected(),
            out=guards.is_out("slide"),
            returned=return_guards.is_returned("slide"),
        )
        .select_related("part", "block", "stain_revision")
        .only(
            "number",
            "revision",
            "rejected_at",
            "checked_at",
            "part__designator",
            "part__case_id",
            "part__revision",
            "block__revision",
            "block__withdrawn_at",
            "block__number",
            "stain_revision__sequence",
            "stain_revision__data",
            "stain_revision__data_sha256",
        )
        .order_by(
            "part__case__number",
            "part__sequence",
            F("block__number").asc(nulls_first=True),
            "number",
        )
    )
    cases = {
        case.pk: case
        for case in with_status(
            scope.filter(pk__in={s.part.case_id for s in selected})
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
    history = histories(user, [slide.pk for slide in selected])
    rows = []
    for slide in selected:
        case = cases[slide.part.case_id]
        status = ""
        if is_closed(case.status):
            status = label_of(case.status)
        elif slide.block and slide.block.is_withdrawn:
            status = "Withdrawn"
        elif slide.is_rejected:
            status = "Rejected"
        elif slide.checked_at:
            status = "Checked"
        if slide.part_rejected:
            status = f"{status} · Part rejected" if status else "Part rejected"
        if slide.out:
            status = status or guards.OUT
        if slide.returned:
            status = status or return_guards.RETURNED
        revision = slide.stain_revision
        stain = frozen(revision)
        current = control(stain, history[slide.pk], active=not status)
        if current.latest and not current.latest.outcome and current.latest.run_id != run_id:
            status = status or "On another open run"
        rows.append(
            Row(
                item_for(case, slide.part, slide.block, slide),
                slide.part_id,
                slide.block_id,
                (
                    case.revision,
                    slide.part.revision,
                    slide.block and slide.block.revision,
                    slide.revision,
                ),
                revision.pk,
                revision.data_sha256,
                stain,
                status,
                current,
            )
        )
    return tuple(rows)


def reviewed_rows(user, slide_ids):
    """Only still-readable selections, including material that left the open queue."""
    require_stainer(user)
    return _rows(user, Slide.objects.filter(pk__in=slide_ids, stain_revision__isnull=False))


def review(user, *, stainer, slide_ids):
    require_stainer(user)
    stainer, keys = evidence.selection(stainer, slide_ids)
    rows = _rows(user, available(user).filter(pk__in=keys))
    if len(rows) != len(keys) or any(not row.control.can_start for row in rows):
        raise ValidationError({"slide_ids": "Choose available slides on open cases."})
    if len({row.stain_revision_id for row in rows}) != 1:
        raise ValidationError({"slide_ids": "Choose slides with the same stain revision."})
    first = rows[0]
    token = evidence.issue(user, "start", material=evidence.start(stainer, rows))
    return Review(
        stainer,
        first.stain,
        first.stain_revision_id,
        first.checksum,
        evidence.asks_fluorescent(first.stain),
        rows,
        token,
    )


def ledger(user, run):
    """Project the reviewed roster, matches and observations for this run."""
    require_stainer(user)
    wanted = Expected.objects.filter(run=run, case_id__in=case_records(user))
    selected = dict(wanted.values_list("slide_id", "pk"))
    if len(selected) != run.expected_count:
        raise Run.DoesNotExist
    rows = _rows(user, Slide.objects.filter(pk__in=selected), run_id=run.pk)
    if len(rows) != len(selected):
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
        matched = scan.outcome == ScanOutcome.MATCHED
        already = matched and entry.expected.member.attempt_id != entry.pk
        observation = Observation(
            scan.pk,
            key,
            labels[key],
            name_of(scan.actor),
            scan.scanned_at,
            ScanOutcome(scan.outcome),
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


def blocked(rows):
    """Once a counted slide is inactive the whole run can only be abandoned."""
    return any(row.status and row.scan_id for row in rows)


def can_finish(rows):
    return any(row.scan_id for row in rows) and not blocked(rows)


def workspace(user, *, run_id):
    run = run_record(user, run_id)
    rows, attempts = ledger(user, run)
    stain = frozen(run.stain_revision)
    result = getattr(run, "result", None)
    places = ()
    end_token = abandon_token = ""
    if not result:
        reviewed = evidence.ledger(run, rows, attempts)
        if can_finish(rows):
            end_token = evidence.issue(user, "end", run_id, material=reviewed)
        else:
            abandon_token = evidence.issue(user, "abandon", run_id, material=reviewed)
    if not result and not blocked(rows):
        items = [row.item for row in rows if not row.status]
        places = custody_evidence.offered(internal=True) if items else ()
        locations = custody_evidence.options(places) if places else ""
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
                    material=reviewed,
                    locations=locations,
                    heads=heads.get(row.item.pk, ""),
                ),
            )
            for row in rows
        )
    counted = sum(row.scan_id is not None for row in rows)
    return Workspace(
        run.pk,
        run.stainer,
        stain,
        run.stain_revision_id,
        run.checksum,
        run.fluorescent,
        evidence.paired(stain, run.fluorescent),
        run.started_at,
        name_of(run.actor),
        result and result.ended_at,
        name_of(result.actor) if result else "",
        Outcome(result.outcome) if result else "",
        result.control_reference if result else "",
        Reaction(result.reaction) if result and result.reaction else "",
        Reaction(result.positive) if result and result.positive else "",
        Reaction(result.negative) if result and result.negative else "",
        result.reason if result else "",
        rows,
        len(rows),
        counted,
        len(rows) - counted,
        any(row.item.is_demonstration for row in rows),
        next((row.expected_id for row in rows if row.token and not row.scan_id), None),
        end_token,
        abandon_token,
        places,
        attempts,
        _lot_entries(run),
    )
