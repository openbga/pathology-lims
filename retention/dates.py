"""Each item's retain-until date, worked out from the active rules as they stand; nothing about a
case is stored.

An item is kept until the latest date its kind's active rules give: the day its start event
happened, in the laboratory's time zone, plus the rule's period (a month or year added to the 29th,
30th or 31st ends on the last day of a shorter month). Where any applicable rule waits for an event
that has not happened (no report signed yet), the date is not known until it has. A cancelled case
that has no signed report never will: its rules counted from the signed report count from the day
it was cancelled. Where a rule covers residual tissue, it is kept at least until the case closes:
its first report is signed, or the case is cancelled. An item no active rule covers has no date.
A retention hold on the case keeps every item whatever the date (retention.services).

Slides of a gynecologic or non-gynecologic cytology case are cytology slides; every other slide is
a histopathology slide. Each part with containers is residual tissue, except on a clinical case,
where it is a clinical specimen: no report is signed on such a case, so nothing keeps the specimen
until sign-out, and its date says nothing about its results. The case has one requisition.
Each signed report version is a report, counted from its own signing.
"""

import calendar
import datetime
from dataclasses import dataclass

from django.utils import timezone

from catalog.models import CaseKind
from core.signoffs import name_of
from custody import material
from stations.models import Kind

from .models import ItemType, PeriodUnit, RetentionHold, RetentionRule, StartEvent
from .permissions import can_keep

CYTOLOGY = (CaseKind.GYN_CYTOLOGY, CaseKind.NONGYN_CYTOLOGY)
# One item of each type, as its row names it.
ITEM_LABELS = {
    ItemType.REPORT: "Report version",
    ItemType.REQUISITION: "Requisition",
    ItemType.HISTOLOGY_SLIDE: "Histopathology slide",
    ItemType.CYTOLOGY_SLIDE: "Cytology slide",
    ItemType.BLOCK: "Block",
    ItemType.RESIDUAL_TISSUE: "Residual tissue",
    ItemType.CLINICAL_SPECIMEN: "Clinical specimen",
}
UNTIL_CLOSED = "Kept at least until sign-out"
WAITS_FOR = {
    StartEvent.REPORT: "the first signed report",
    "closed": "sign-out",
}


def add_period(day, amount, unit):
    if unit == PeriodUnit.DAYS:
        return day + datetime.timedelta(days=amount)
    months = amount * 12 if unit == PeriodUnit.YEARS else amount
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    return datetime.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True)
class Kept:
    """When an item may leave retention: `until` (a date), or None while it waits for `waits` (an
    event's wording) or because no active rule covers it (`waits` empty). `rule` is the rule that
    gives the date, or None."""

    until: datetime.date | None
    rule: RetentionRule | None
    waits: str = ""

    @property
    def basis(self):
        if self.rule is not None:
            return self.rule.period
        if self.until is not None or self.waits == WAITS_FOR["closed"]:
            return UNTIL_CLOSED
        return ""


def retain_until(item_type, starts, rules, *, closed_on=None):
    """`starts`: {StartEvent: date or None}. `rules`: the active rules. `closed_on`: for residual
    tissue, the day the case closed, or None while it is open."""
    applicable = [rule for rule in rules if rule.item_type == item_type]
    if not applicable:
        return Kept(None, None)
    latest, deciding = None, None
    for rule in applicable:
        start = starts.get(rule.starts_from)
        if start is None:
            return Kept(None, rule, WAITS_FOR.get(rule.starts_from, "its start"))
        until = add_period(start, rule.amount, rule.unit)
        if latest is None or until > latest:
            latest, deciding = until, rule
    if item_type == ItemType.RESIDUAL_TISSUE:
        if closed_on is None:
            return Kept(None, None, WAITS_FOR["closed"])
        if latest is None or closed_on > latest:
            return Kept(closed_on, None)
    return Kept(latest, deciding)


@dataclass(frozen=True)
class Row:
    identifier: str
    item_type: str
    label: str
    kept: Kept


@dataclass(frozen=True)
class Hold:
    pk: int
    reason: str
    placed_by: str
    placed_at: datetime.datetime
    released_by: str
    released_at: datetime.datetime | None
    release_reason: str


@dataclass(frozen=True)
class Panel:
    case_id: int
    rows: tuple
    hold: Hold | None
    released: tuple
    has_rules: bool
    can_keep: bool

    @property
    def dates_specimens(self):
        """Whether a clinical specimen has a date, which does not wait for its results."""
        return any(
            row.item_type == ItemType.CLINICAL_SPECIMEN and row.kept.until for row in self.rows
        )


def _day(moment):
    return timezone.localdate(moment) if moment else None


def slide_type(case_kind):
    """The item type of a slide of a case of this kind."""
    return ItemType.CYTOLOGY_SLIDE if case_kind in CYTOLOGY else ItemType.HISTOLOGY_SLIDE


def part_type(case_kind):
    """The item type of a part of a case of this kind."""
    if case_kind == CaseKind.CLINICAL:
        return ItemType.CLINICAL_SPECIMEN
    return ItemType.RESIDUAL_TISSUE


def _versions(case_id):
    from reports.models import ReportVersion

    return list(
        ReportVersion.objects.filter(report__case_id=case_id)
        .order_by("signed_at", "sequence")
        .values_list("number", "signed_at")
    )


def _holds(case_id):
    holds = (
        RetentionHold.objects.filter(case_id=case_id)
        .select_related("placed_by", "released_by")
        .order_by("-placed_at", "-pk")
    )
    return [
        Hold(
            hold.pk,
            hold.reason,
            name_of(hold.placed_by),
            hold.placed_at,
            name_of(hold.released_by) if hold.released_by_id else "",
            hold.released_at,
            hold.release_reason,
        )
        for hold in holds
    ]


def case_starts(collected_on, received_at, first_signed_at, cancelled_at):
    """({StartEvent: date or None}, the day the case closed or None) for a case collected on
    `collected_on`, received at `received_at`, whose first report version was signed at
    `first_signed_at` (or None) and cancelled at `cancelled_at` (or None). Material and the
    requisition count Report signed from the first signed report. A cancelled case with no
    signed report will never have one: it counts from its cancellation."""
    closed_on = _day(first_signed_at) or _day(cancelled_at)
    return {
        StartEvent.COLLECTION: collected_on,
        StartEvent.RECEIPT: _day(received_at),
        StartEvent.REPORT: closed_on,
    }, closed_on


def case_rows(case, facts, rules):
    """The case's records and material with their retain-until dates: its report versions, its
    requisition, then each part, block and slide in custody order (custody.material)."""
    versions = _versions(case.pk)
    starts, closed_on = case_starts(
        facts.collected_on,
        facts.received_at,
        versions[0][1] if versions else None,
        facts.cancelled_at,
    )
    rows = [
        Row(
            number,
            ItemType.REPORT,
            ITEM_LABELS[ItemType.REPORT],
            retain_until(ItemType.REPORT, {**starts, StartEvent.REPORT: _day(signed)}, rules),
        )
        for number, signed in versions
    ]
    rows.append(
        Row(
            case.number,
            ItemType.REQUISITION,
            ITEM_LABELS[ItemType.REQUISITION],
            retain_until(ItemType.REQUISITION, starts, rules),
        )
    )
    types = {
        Kind.PART: part_type(facts.case_kind),
        Kind.BLOCK: ItemType.BLOCK,
        Kind.SLIDE: slide_type(facts.case_kind),
    }
    for record in material.items(case):
        item_type = types[record.item.kind]
        rows.append(
            Row(
                record.item.identifier,
                item_type,
                ITEM_LABELS[item_type],
                retain_until(item_type, starts, rules, closed_on=closed_on),
            )
        )
    return tuple(rows)


def case_panel(user, facts):
    """The Retention panel of the case's page, drawn in its one reading: every staff role that
    opens the case sees it (custody.material.case_key checks the reader)."""
    case = material.case_key(user, facts.pk)
    rules = list(RetentionRule.objects.filter(is_active=True))
    holds = _holds(case.pk)
    open_hold = next((hold for hold in holds if hold.released_at is None), None)
    return Panel(
        case.pk,
        case_rows(case, _Facts.of(case, facts), rules),
        open_hold,
        tuple(hold for hold in holds if hold.released_at is not None),
        bool(rules),
        can_keep(user),
    )


@dataclass(frozen=True)
class _Facts:
    case_kind: str
    collected_on: datetime.date
    received_at: datetime.datetime
    cancelled_at: datetime.datetime | None

    @classmethod
    def of(cls, case, facts):
        return cls(facts.case_kind, facts.collected_on, facts.received_at, case.cancelled_at)
