"""One checking decision for locked changes and the same slide's history on a page."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Exists, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce

from cases.selectors import case_records
from catalog.models import StainKind
from core.signoffs import name_of
from histology.models import Slide
from requisitions.status import rejected_parts

from .lots import UsedLot, of_run, used
from .models import Member, Outcome, Reaction

RUN_KINDS = (StainKind.SPECIAL, StainKind.IHC, StainKind.ISH)
FAILED = (Outcome.UNACCEPTABLE, Outcome.MISSING)


@dataclass(frozen=True)
class Visit:
    run_id: int
    stainer: str
    operator: str
    started_at: datetime
    scanned_at: datetime
    scanned_by: str
    ended_at: datetime | None
    ended_by: str
    outcome: Outcome | str
    control_reference: str
    reaction: Reaction | str
    positive: Reaction | str
    negative: Reaction | str
    reason: str
    lots: tuple[UsedLot, ...] = ()


@dataclass(frozen=True)
class Control:
    required: bool
    blocked: bool
    reason: str
    latest: Visit | None
    history: tuple[Visit, ...]
    can_start: bool
    readable_run_ids: frozenset[int] = frozenset()


def part_rejected():
    """On a scoped slide, whether direct or cut from a block."""
    return Exists(rejected_parts(OuterRef("part__case_id")).filter(part_id=OuterRef("part_id")))


def supported():
    return Q(stain_revision__data__stain__kind__in=RUN_KINDS) | Q(
        stain_revision__data__stain__needs_control=True
    )


def latest_member():
    """On the outer Slide. Unfinished memberships count. An abandoned one never governs."""
    return (
        Member.objects.filter(slide_id=OuterRef("pk"))
        .exclude(expected__run__result__outcome=Outcome.ABANDONED)
        .order_by("-pk")
    )


def _reason(required, outcome):
    # None has no history. The empty string identifies an open membership.
    if outcome == "":
        return "The stain run is still open."
    if required:
        if outcome is None:
            return "This slide needs a completed run with an acceptable control."
        if outcome == Outcome.MISSING:
            return "The required control result is missing."
        if outcome != Outcome.ACCEPTABLE:
            return "The control was not acceptable."
    return ""


def checking_reasons(user, slide_ids):
    """Read again after locking all selected slides, before recording any check."""
    current = latest_member().annotate(
        decision=Coalesce("expected__run__result__outcome", Value(""))
    )
    rows = (
        Slide.objects.filter(pk__in=slide_ids, part__case_id__in=case_records(user))
        .annotate(latest=Subquery(current.values("decision")[:1]), inactive=part_rejected())
        .values_list("pk", "stain_revision__data__stain__needs_control", "latest", "inactive")
    )
    return {
        pk: "Part rejected." if inactive else _reason(required, outcome)
        for pk, required, outcome, inactive in rows
    }


def control(stain, history, *, active):
    latest = next((row for row in history if row.outcome != Outcome.ABANDONED), None)
    reason = _reason(stain.needs_control, latest and latest.outcome) if active else ""
    return Control(
        stain.needs_control,
        bool(reason),
        reason,
        latest,
        tuple(history),
        active
        and (stain.needs_control or stain.kind in RUN_KINDS)
        and (latest is None or bool(latest.outcome)),
    )


def histories(user, slide_ids):
    """Project only actual memberships of the selected, readable slides."""
    events = (
        Member.objects.filter(slide_id__in=slide_ids, expected__case_id__in=case_records(user))
        .select_related(
            "attempt__scan__actor",
            "expected__run__actor",
            "expected__run__result__actor",
        )
        .only(
            "slide_id",
            "attempt__scan__scanned_at",
            "attempt__scan__actor__first_name",
            "attempt__scan__actor__last_name",
            "attempt__scan__actor__username",
            "expected__run__stainer",
            "expected__run__started_at",
            "expected__run__actor__first_name",
            "expected__run__actor__last_name",
            "expected__run__actor__username",
            "expected__run__result__ended_at",
            "expected__run__result__outcome",
            "expected__run__result__control_reference",
            "expected__run__result__reaction",
            "expected__run__result__positive",
            "expected__run__result__negative",
            "expected__run__result__reason",
            "expected__run__result__actor__first_name",
            "expected__run__result__actor__last_name",
            "expected__run__result__actor__username",
        )
        .annotate(lots=of_run("expected__run_id"))
        .order_by("slide_id", "-pk")
    )
    history = defaultdict(list)
    for member in events:
        run = member.expected.run
        scan = member.attempt.scan
        result = getattr(run, "result", None)
        history[member.slide_id].append(
            Visit(
                run.pk,
                run.stainer,
                name_of(run.actor),
                run.started_at,
                scan.scanned_at,
                name_of(scan.actor),
                result and result.ended_at,
                name_of(result.actor) if result else "",
                Outcome(result.outcome) if result else "",
                result.control_reference if result else "",
                Reaction(result.reaction) if result and result.reaction else "",
                Reaction(result.positive) if result and result.positive else "",
                Reaction(result.negative) if result and result.negative else "",
                result.reason if result else "",
                used(member.lots, run.started_at),
            )
        )
    return history
