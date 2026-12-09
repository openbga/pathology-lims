"""Ages, masks, digests and number parsing: pure functions, no database."""

from datetime import date

import pytest
from django.test import override_settings

from patients.ages import Age, age_on, age_range, age_text, range_upper_years, years_before
from patients.masking import MASK, key_digest, mask
from patients.selectors import number_from


def age(born, day, **kwargs):
    found = age_on(born, day, **kwargs)
    return found and (found.value, found.unit, found.estimated)


def test_years_from_two_years_on():
    assert age(date(2020, 6, 15), date(2023, 6, 15)) == (3, "years", False)
    assert age(date(2020, 6, 15), date(2022, 6, 15)) == (2, "years", False)
    assert age(date(1961, 4, 17), date(2026, 12, 8)) == (65, "years", False)


def test_the_day_before_a_birthday_is_still_the_younger_age():
    assert age(date(2000, 6, 15), date(2026, 6, 14)) == (25, "years", False)
    assert age(date(2000, 6, 15), date(2026, 6, 15)) == (26, "years", False)
    assert age(date(2000, 6, 15), date(2026, 6, 16)) == (26, "years", False)
    assert age(date(2000, 12, 31), date(2026, 1, 1)) == (25, "years", False)


def test_months_below_two_years():
    assert age(date(2025, 1, 10), date(2026, 12, 9)) == (22, "months", False)
    assert age(date(2025, 1, 10), date(2026, 12, 10)) == (23, "months", False)
    assert age(date(2025, 1, 10), date(2026, 1, 10)) == (12, "months", False)
    assert age(date(2025, 1, 10), date(2026, 1, 9)) == (11, "months", False)
    assert age(date(2026, 1, 31), date(2026, 2, 28)) == (28, "days", False)
    assert age(date(2026, 1, 10), date(2026, 2, 10)) == (1, "months", False)


def test_days_in_the_first_month():
    assert age(date(2026, 12, 8), date(2026, 12, 8)) == (0, "days", False)
    assert age(date(2026, 12, 1), date(2026, 12, 8)) == (7, "days", False)
    assert age(date(2026, 11, 10), date(2026, 12, 9)) == (29, "days", False)
    assert age(date(2026, 11, 10), date(2026, 12, 10)) == (1, "months", False)


def test_a_birth_on_29_february():
    born = date(2000, 2, 29)
    assert age(born, date(2026, 2, 28)) == (25, "years", False)
    assert age(born, date(2026, 3, 1)) == (26, "years", False)
    assert age(born, date(2028, 2, 29)) == (28, "years", False)
    assert age(date(2024, 2, 29), date(2025, 2, 28)) == (11, "months", False)
    assert age(date(2024, 2, 29), date(2025, 3, 1)) == (12, "months", False)


def test_a_date_after_the_day_or_missing_gives_no_age():
    assert age_on(date(2026, 12, 9), date(2026, 12, 8)) is None
    assert age_on(None, date(2026, 12, 8)) is None
    assert age_on("1961-04-17", date(2026, 12, 8)) is None


def test_an_estimated_age_says_so():
    found = age_on(date(1961, 4, 17), date(2026, 12, 8), estimated=True)
    assert found.estimated and str(found) == "65 years (estimated)"


@pytest.mark.parametrize(
    ("value", "unit", "text"),
    [
        (1, "years", "1 year"),
        (2, "years", "2 years"),
        (1, "months", "1 month"),
        (11, "months", "11 months"),
        (0, "days", "0 days"),
        (1, "days", "1 day"),
    ],
)
def test_age_text_is_singular_for_one(value, unit, text):
    assert str(Age(value, unit)) == text


# The one age rule (patients.ages): (born, day, clinical age, the range a reader without the
# permission sees). The range is the same on both sides of a birthday and of a new year in the
# first two years, so it never gives the day or month of birth.
AGE_RULE = [
    (date(1970, 3, 15), date(2025, 3, 14), "54 years", "54–55 years"),
    (date(1970, 3, 15), date(2025, 3, 15), "55 years", "54–55 years"),
    (date(1970, 3, 15), date(2025, 12, 31), "55 years", "54–55 years"),
    (date(2024, 12, 25), date(2024, 12, 31), "6 days", "Under 2 years"),
    (date(2024, 12, 25), date(2025, 1, 1), "7 days", "Under 2 years"),
    (date(2024, 12, 25), date(2025, 12, 31), "12 months", "Under 2 years"),
    (date(2020, 2, 29), date(2022, 2, 28), "23 months", "1–2 years"),
    (date(2020, 2, 29), date(2022, 3, 1), "2 years", "1–2 years"),
    (date(2026, 12, 9), date(2026, 12, 9), "0 days", "Under 2 years"),
]


@pytest.mark.parametrize(("born", "day", "clinical", "band"), AGE_RULE)
def test_the_clinical_age_for_a_holder_and_the_range_for_everyone_else(born, day, clinical, band):
    assert age_text(born, day, precise=True) == clinical
    assert age_text(born, day) == band
    assert age_text(born, day, estimated=True) == f"{band} (estimated)"
    assert age_text(born, day, estimated=True, precise=True) == f"{clinical} (estimated)"
    assert age_range(range_upper_years(born, day)) == band


def test_the_range_is_worked_out_from_its_upper_bound_alone():
    assert range_upper_years(date(1970, 3, 15), date(2025, 3, 14)) == 55
    assert range_upper_years(date(2025, 6, 1), date(2025, 6, 1)) == 1  # the youngest share 1
    assert range_upper_years(date(2024, 6, 1), date(2025, 1, 1)) == 1
    assert range_upper_years(date(2023, 6, 1), date(2025, 1, 1)) == 2
    assert [age_range(upper) for upper in (None, 1, 2, 3, 100)] == [
        "",
        "Under 2 years",
        "1–2 years",
        "2–3 years",
        "99–100 years",
    ]
    assert age_range(55, estimated=True) == "54–55 years (estimated)"


def test_no_age_without_a_date_of_birth_or_before_it():
    for precise in (True, False):
        assert age_text(None, date(2025, 6, 1), precise=precise) == ""
        assert age_text(date(2025, 6, 2), date(2025, 6, 1), precise=precise) == ""
    assert range_upper_years(None, date(2025, 6, 1)) is None
    assert range_upper_years(date(2025, 6, 2), date(2025, 6, 1)) is None


def test_years_before_on_29_february_uses_28_february_in_a_year_without_it():
    assert years_before(date(2028, 2, 29), 1) == date(2027, 2, 28)
    assert years_before(date(2028, 2, 29), 4) == date(2024, 2, 29)
    assert years_before(date(2028, 2, 29), 100) == date(1928, 2, 29)
    assert years_before(date(2100, 2, 28), 100) == date(2000, 2, 28)
    assert years_before(date(2024, 2, 29), 150) == date(1874, 2, 28)
    assert years_before(date(2026, 12, 8), 150) == date(1876, 12, 8)


# --- mask and digest ---------------------------------------------------------------------------


def test_a_value_of_eight_or_more_characters_shows_its_last_four():
    assert mask("12345678") == f"{MASK}5678"
    assert mask("DEMO-000101") == f"{MASK}0101"
    assert mask("  ABCDEFGH  ") == f"{MASK}EFGH"


def test_a_shorter_value_shows_only_dots():
    assert mask("1234567") == MASK
    assert mask("A") == MASK
    assert mask("") == MASK
    assert mask(None) == MASK
    assert mask("   1234   ") == MASK
    assert set(MASK) == {"·"}


def test_the_digest_is_stable_and_differs_by_key():
    assert key_digest("demo000101") == key_digest("demo000101")
    assert key_digest("demo000101") != key_digest("demo000102")
    assert key_digest("") == key_digest(None)
    assert len(key_digest("x")) == 64 and int(key_digest("x"), 16) >= 0
    assert "demo000101" not in key_digest("demo000101")


def test_the_digest_depends_on_the_deployments_secret():
    plain = key_digest("demo000101")
    with override_settings(SECRET_KEY="another-synthetic-secret-key-for-tests-only-0123456789"):
        assert key_digest("demo000101") != plain
    assert key_digest("demo000101") == plain


# --- patient numbers as typed ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("PT-000123", "PT-000123"),
        ("pt 123", "PT-000123"),
        ("PT000123", "PT-000123"),
        ("  Pt-123  ", "PT-000123"),
        ("PT-1", "PT-000001"),
        ("PT-0000000007", "PT-000007"),
        ("PT 1234567", "PT-1234567"),
        ("pt-000000", "PT-000000"),
    ],
)
def test_number_from_reads_the_ways_a_number_is_typed(text, number):
    assert number_from(text) == number


@pytest.mark.parametrize(
    "text",
    ["", None, "junk", "PT-", "PT-12a", "PT--1", "XPT-000123", "PT-000123 extra", "123", "PT 1 2"],
)
def test_number_from_refuses_anything_else(text):
    assert number_from(text) is None
