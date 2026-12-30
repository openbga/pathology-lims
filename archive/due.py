"""Blocks and slides due for disposal: past their retain-until date and free to be disposed of.

An item is due on the laboratory date `today` when:

- its case is closed: signed out, or cancelled (retention.dates counts a cancelled case without a
  signed report from its cancellation);
- the case has no open retention hold;
- its retain-until date, worked out from the active rules as they stand (retention.dates), is
  before `today`; an item no active rule covers has no date and is never due;
- it is neither a withdrawn block, a rejected slide nor a slide of a withdrawn block;
- it is not out on a loan or a send-out and not returned to a referring laboratory
  (archive.selectors.away);
- no order for further work needs it (further_work.status.needed), whether the order is
  outstanding or completed and waiting for its addendum;
- it was not received from a referring laboratory: received material is owed back until its
  return is recorded (consultations.return_guards.due), and is then away;
- it is in no disposal that is authorized or carried out (a cancelled one released it).

An item recorded at a location outside the laboratory is refused when a batch is authorized or
carried out (archive.disposals), as filing refuses it: that check reads each item's custody chain
and is made only for the cases chosen.

Nothing is stored: the dates come from the rules each time. The cases are first narrowed in the
database by each rule's start event (a case whose start is too recent for a rule cannot be past
it), then worked out exactly here.
"""

import datetime
from dataclasses import dataclass

from django.db.models import Exists, F, Min, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from cases.days import laboratory_zone
from cases.models import Case
from histology.models import Block, Slide, block_label, slide_label
from retention.dates import add_period, case_starts, retain_until, slide_type
from retention.models import ItemType, RetentionHold, RetentionRule, StartEvent
from stations.models import Kind

from .models import DisposalItem

DUE_TYPES = (ItemType.BLOCK, ItemType.HISTOLOGY_SLIDE, ItemType.CYTOLOGY_SLIDE)


@dataclass(frozen=True)
class DueItem:
    kind: str
    pk: int
    identifier: str
    retain_until: datetime.date


@dataclass(frozen=True)
class DueCase:
    """One case with blocks or slides due: `items` in identifier order."""

    case_id: int
    number: str
    is_demonstration: bool
    items: tuple

    @property
    def blocks(self):
        return sum(1 for item in self.items if item.kind == Kind.BLOCK)

    @property
    def slides(self):
        return sum(1 for item in self.items if item.kind == Kind.SLIDE)

    @property
    def retain_until(self):
        """The latest retain-until date of its due items."""
        return max(item.retain_until for item in self.items)


def latest_start(rule, today):
    """The latest start day whose period under `rule` ends before `today`: a later start cannot
    be past the rule (retention.dates.add_period never goes back as the start moves forward)."""
    if rule.unit == "days":
        day = today - datetime.timedelta(days=rule.amount + 1)
    else:
        months = rule.amount * 12 if rule.unit == "years" else rule.amount
        index = today.year * 12 + today.month - 1 - months
        day = datetime.date(index // 12, index % 12 + 1, 1) - datetime.timedelta(days=1)
    one = datetime.timedelta(days=1)
    while add_period(day + one, rule.amount, rule.unit) < today:
        day += one
    while add_period(day, rule.amount, rule.unit) >= today:
        day -= one
    return day


def _day_start(day):
    return datetime.datetime.combine(day, datetime.time.min, tzinfo=laboratory_zone())


def _started_by(rule, today):
    """The condition on a case that its start event under `rule` is early enough to be past it."""
    last = latest_start(rule, today)
    after = _day_start(last + datetime.timedelta(days=1))
    return {
        StartEvent.COLLECTION: Q(collected_on__lte=last),
        StartEvent.RECEIPT: Q(received_at__lt=after),
        StartEvent.REPORT: Q(closed_at__lt=after),
    }[rule.starts_from]


def _first_signed():
    from reports.models import ReportVersion

    return Subquery(
        ReportVersion.objects.filter(report__case_id=OuterRef("pk"))
        .values("report__case_id")
        .annotate(first=Min("signed_at"))
        .values("first")[:1]
    )


def _candidates(rules, today, case_ids):
    """The closed cases without an open retention hold whose start events may put some type of
    their material past its rules."""
    by_type = {}
    for rule in rules:
        by_type.setdefault(rule.item_type, []).append(rule)
    early = Q(pk__in=[])
    for type_rules in by_type.values():
        condition = Q()
        for rule in type_rules:
            condition &= _started_by(rule, today)
        early |= condition
    cases = (
        Case.objects.annotate(
            first_signed=_first_signed(), closed_at=Coalesce("first_signed", "cancelled_at")
        )
        .filter(closed_at__isnull=False)
        .exclude(Exists(RetentionHold.objects.filter(case_id=OuterRef("pk"), released_at=None)))
        .filter(early)
    )
    if case_ids is not None:
        cases = cases.filter(pk__in=case_ids)
    return cases.annotate(kind=F("case_type__kind")).values_list(
        "pk",
        "number",
        "is_demonstration",
        "collected_on",
        "received_at",
        "cancelled_at",
        "first_signed",
        "kind",
        named=True,
    )


def _dates(rules, today, case_ids):
    """{case id: (row, {Kind: retain-until date})} for the kinds of material past their date."""
    found = {}
    for row in _candidates(rules, today, case_ids):
        starts, _closed = case_starts(
            row.collected_on, row.received_at, row.first_signed, row.cancelled_at
        )
        past = {}
        for kind, item_type in ((Kind.BLOCK, ItemType.BLOCK), (Kind.SLIDE, slide_type(row.kind))):
            until = retain_until(item_type, starts, rules).until
            if until is not None and until < today:
                past[kind] = until
        if past:
            found[row.pk] = (row, past)
    return found


def _taken(blocks, slides, exclude_disposal):
    taken = DisposalItem.objects.filter(
        Q(block_id__in=blocks) | Q(slide_id__in=slides), released=False
    )
    if exclude_disposal is not None:
        taken = taken.exclude(disposal_id=exclude_disposal)
    return {
        (Kind.BLOCK, block) if block else (Kind.SLIDE, slide)
        for block, slide in taken.values_list("block_id", "slide_id")
    }


def _owed(blocks, slides):
    """The received blocks and slides not yet returned to the referring laboratory: they belong
    to it, so they are never due for disposal here."""
    from consultations.return_guards import due

    return {
        (Kind.BLOCK, block) if block else (Kind.SLIDE, slide)
        for block, slide in due()
        .filter(Q(block_id__in=blocks) | Q(slide_id__in=slides))
        .values_list("block_id", "slide_id")
    }


def due_cases(today, *, case_ids=None, exclude_disposal=None):
    """The cases with blocks or slides due for disposal on `today`, each with its due items,
    oldest retain-until date first. `case_ids` narrows them to those cases; `exclude_disposal`
    counts the items of that disposal as free (to check them again before it is carried out)."""
    from further_work.status import awaiting, needed, outstanding

    from .selectors import away

    rules = list(RetentionRule.objects.filter(is_active=True, item_type__in=DUE_TYPES))
    if not rules:
        return []
    dates = _dates(rules, today, case_ids)
    if not dates:
        return []
    block_cases = [pk for pk, (_row, past) in dates.items() if Kind.BLOCK in past]
    slide_cases = [pk for pk, (_row, past) in dates.items() if Kind.SLIDE in past]
    blocks = list(
        Block.objects.filter(part__case_id__in=block_cases, withdrawn_at__isnull=True).values_list(
            "pk", "part__case_id", "part__designator", "part__sequence", "number"
        )
    )
    slides = list(
        Slide.objects.filter(part__case_id__in=slide_cases, rejected_at__isnull=True)
        .exclude(block__withdrawn_at__isnull=False)
        .values_list(
            "pk", "part__case_id", "part__designator", "part__sequence", "block__number", "number"
        )
    )
    block_ids = [row[0] for row in blocks]
    slide_ids = [row[0] for row in slides]
    unavailable = (
        set(away(block_ids, slide_ids))
        | _owed(block_ids, slide_ids)
        | _taken(block_ids, slide_ids, exclude_disposal)
        | set(needed(outstanding(), block_ids, slide_ids))
        | set(needed(awaiting(), block_ids, slide_ids))
    )
    items = {}
    for pk, case_id, designator, sequence, number in blocks:
        if (Kind.BLOCK, pk) in unavailable:
            continue
        row, past = dates[case_id]
        items.setdefault(case_id, []).append(
            (
                (sequence, number, 0),
                DueItem(
                    Kind.BLOCK,
                    pk,
                    block_label(row.number, designator, number),
                    past[Kind.BLOCK],
                ),
            )
        )
    for pk, case_id, designator, sequence, block_number, number in slides:
        if (Kind.SLIDE, pk) in unavailable:
            continue
        row, past = dates[case_id]
        items.setdefault(case_id, []).append(
            (
                (sequence, block_number or 0, number),
                DueItem(
                    Kind.SLIDE,
                    pk,
                    slide_label(row.number, designator, block_number, number),
                    past[Kind.SLIDE],
                ),
            )
        )
    found = [
        DueCase(
            case_id,
            dates[case_id][0].number,
            dates[case_id][0].is_demonstration,
            tuple(item for _order, item in sorted(rows, key=lambda pair: pair[0])),
        )
        for case_id, rows in items.items()
    ]
    return sorted(found, key=lambda case: (case.retain_until, case.number))
