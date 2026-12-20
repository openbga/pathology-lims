"""Retain-until dates from the rules as they stand (retention.dates), without a database."""

import datetime

import pytest

from retention.dates import UNTIL_CLOSED, add_period, retain_until
from retention.models import ItemType, PeriodUnit, RetentionRule, StartEvent

D = datetime.date


def rule(item_type, amount, unit, starts_from, pk=None):
    return RetentionRule(
        pk=pk, item_type=item_type, amount=amount, unit=unit, starts_from=starts_from, source="Test"
    )


@pytest.mark.parametrize(
    ("day", "amount", "unit", "expected"),
    [
        (D(2024, 2, 29), 1, PeriodUnit.YEARS, D(2025, 2, 28)),
        (D(2024, 2, 29), 4, PeriodUnit.YEARS, D(2028, 2, 29)),
        (D(2026, 1, 31), 1, PeriodUnit.MONTHS, D(2026, 2, 28)),
        (D(2026, 11, 30), 3, PeriodUnit.MONTHS, D(2027, 2, 28)),
        (D(2026, 12, 15), 13, PeriodUnit.MONTHS, D(2028, 1, 15)),
        (D(2026, 12, 31), 1, PeriodUnit.DAYS, D(2027, 1, 1)),
        (D(2026, 3, 1), 14, PeriodUnit.DAYS, D(2026, 3, 15)),
    ],
)
def test_a_period_ends_on_the_same_day_or_the_last_of_a_shorter_month(day, amount, unit, expected):
    assert add_period(day, amount, unit) == expected


STARTS = {
    StartEvent.COLLECTION: D(2026, 3, 2),
    StartEvent.RECEIPT: D(2026, 3, 3),
    StartEvent.REPORT: D(2026, 3, 9),
}


def test_the_latest_date_of_the_active_rules_applies_and_names_its_rule():
    federal = rule(ItemType.BLOCK, 2, PeriodUnit.YEARS, StartEvent.RECEIPT, pk=1)
    state = rule(ItemType.BLOCK, 20, PeriodUnit.YEARS, StartEvent.COLLECTION, pk=2)
    other = rule(ItemType.REPORT, 30, PeriodUnit.YEARS, StartEvent.REPORT, pk=3)
    kept = retain_until(ItemType.BLOCK, STARTS, [federal, state, other])
    assert kept.until == D(2046, 3, 2) and kept.rule is state
    assert kept.basis == "20 years from collection"


def test_no_rule_gives_no_date_and_a_rule_waiting_for_a_report_gives_none_yet():
    assert retain_until(ItemType.BLOCK, STARTS, []) == retain_until(ItemType.BLOCK, STARTS, [])
    none = retain_until(ItemType.BLOCK, STARTS, [])
    assert none.until is None and none.waits == "" and none.basis == ""
    waiting = retain_until(
        ItemType.HISTOLOGY_SLIDE,
        {**STARTS, StartEvent.REPORT: None},
        [
            rule(ItemType.HISTOLOGY_SLIDE, 10, PeriodUnit.YEARS, StartEvent.RECEIPT),
            rule(ItemType.HISTOLOGY_SLIDE, 1, PeriodUnit.YEARS, StartEvent.REPORT),
        ],
    )
    assert waiting.until is None and waiting.waits == "the first signed report"
    assert waiting.basis == "1 year from report signed"


def test_residual_tissue_is_kept_at_least_until_the_case_closes():
    weeks = rule(ItemType.RESIDUAL_TISSUE, 14, PeriodUnit.DAYS, StartEvent.RECEIPT)
    open_case = retain_until(ItemType.RESIDUAL_TISSUE, STARTS, [weeks])
    assert open_case.until is None and open_case.waits == "sign-out"
    assert open_case.basis == UNTIL_CLOSED
    late = retain_until(ItemType.RESIDUAL_TISSUE, STARTS, [weeks], closed_on=D(2026, 4, 1))
    assert late.until == D(2026, 4, 1) and late.rule is None and late.basis == UNTIL_CLOSED
    early = retain_until(ItemType.RESIDUAL_TISSUE, STARTS, [weeks], closed_on=D(2026, 3, 9))
    assert early.until == D(2026, 3, 17) and early.rule is weeks
    no_rule = retain_until(ItemType.RESIDUAL_TISSUE, STARTS, [], closed_on=D(2026, 3, 9))
    assert no_rule.until is None and no_rule.waits == "" and no_rule.basis == ""


def test_a_period_reads_in_words():
    assert rule(ItemType.REPORT, 1, PeriodUnit.YEARS, StartEvent.REPORT).period == (
        "1 year from report signed"
    )
    assert rule(ItemType.REPORT, 10, PeriodUnit.YEARS, StartEvent.RECEIPT).period == (
        "10 years from receipt in the laboratory"
    )
