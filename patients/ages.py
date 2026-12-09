"""The laboratory's day and a patient's age, as every page and service of the product works them
out: the one age rule, which patients and cases both call.

"Today" is the date in the laboratory's time zone (settings.TIME_ZONE) by the application's clock,
never the zone active on the thread.

How precisely an age is shown. The date of birth is patient information, and a precise age gives it
away ("10 days" on a known day is a birth date; "54 years" turning into "55 years" overnight is a
birthday), so the clinical age is treated as the date of birth itself:

- every page, list, search result, picker, notice, history entry and audit payload, for every
  reader, holders of "Can view patient information" included, shows the age range (age_range): the
  ages the patient can have in the calendar year of the day, "54–55 years", with the two youngest
  cohorts together as "Under 2 years", the same across a birthday. It is worked out from the range's
  upper bound, range_upper_years(birth_date, day) = max(1, day.year - birth year), which is all a
  record keeps to show it again later (a case keeps the bound of its collection day);
- the clinical age (age_on, Age: whole years from two years on, whole months below that, days in
  the first month) is put on a page only as part of a reveal, on the reveal's terms: inside the
  reveal's transaction, on the acting account as held there, after the laboratory role and the
  permission are checked and the laboratory's first-reveal confirmation is decided
  (core.reveal_confirmation.may_reveal), read in that transaction, in the answer that also notes
  the read (core.access, kind "revealed", the patient as its target). On a patient's page that is
  the date of birth's reveal, which shows the clinical age today beside the date. A page of
  another app (a case's age at collection) follows the same terms, its reveal noted against the
  case's patient.

Residual, an assumption for the owner: a range with the day it applies to gives the birth year
(the range "54–55 years" in 2025 means born in 1970). The rule hides the day and month of birth,
not the year.
"""

from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

# A date of birth more than this many years ago is taken for a typing mistake.
OLDEST_YEARS = 150


@sensitive_variables()
def lab_today():
    """Today in the laboratory's time zone."""
    return timezone.localdate(timezone.now(), ZoneInfo(settings.TIME_ZONE))


@sensitive_variables()
def years_before(day, years):
    """The same day of the month `years` years before `day`; 28 February for 29 February in a
    year without it."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


UNITS = {"years": ("year", "years"), "months": ("month", "months"), "days": ("day", "days")}


@dataclass(frozen=True)
class Age:
    value: int
    unit: str  # years, months or days
    estimated: bool = False

    @sensitive_variables()
    def __str__(self):
        one, many = UNITS[self.unit]
        text = f"{self.value} {one if self.value == 1 else many}"
        return f"{text} (estimated)" if self.estimated else text


@sensitive_variables()
def age_on(birth_date, day, *, estimated=False):
    """The age on `day` of a person born on `birth_date` (an Age), or None when no date is recorded
    or it is after `day`."""
    if not isinstance(birth_date, date) or birth_date > day:
        return None
    before_birthday = (day.month, day.day) < (birth_date.month, birth_date.day)
    years = day.year - birth_date.year - before_birthday
    if years >= 2:
        return Age(years, "years", estimated)
    months = (day.year - birth_date.year) * 12 + day.month - birth_date.month
    months -= day.day < birth_date.day
    if months >= 1:
        return Age(months, "months", estimated)
    return Age((day - birth_date).days, "days", estimated)


@sensitive_variables()
def range_upper_years(birth_date, day):
    """The upper bound of the age range shown on `day` for a person born on `birth_date`: the age
    they reach in `day`'s calendar year, at least 1 (the two youngest cohorts share one range), or
    None when no date of birth is recorded or it is after `day` (as age_on)."""
    if not isinstance(birth_date, date) or birth_date > day:
        return None
    return max(1, day.year - birth_date.year)


@sensitive_variables()
def age_range(upper_years, estimated=False):
    """The age range with upper bound `upper_years` (range_upper_years), as every reader without
    the permission sees an age: "Under 2 years", "54–55 years", marked estimated when the date of
    birth was; "" when there is none. A pure formatter, for any caller and any stored bound."""
    if upper_years is None:
        return ""
    text = "Under 2 years" if upper_years < 2 else f"{upper_years - 1}–{upper_years} years"
    return f"{text} (estimated)" if estimated else text


@sensitive_variables()
def age_text(birth_date, day, *, estimated=False, precise=False):
    """The age on `day` of a person born on `birth_date` as text: the age range, or the clinical age
    when `precise` (only inside a reveal: the module docstring); "" when no date is recorded (or it
    is after `day`). A pure formatter of a date its caller already holds."""
    if precise:
        age = age_on(birth_date, day, estimated=estimated)
        return str(age) if age else ""
    return age_range(range_upper_years(birth_date, day), estimated)
