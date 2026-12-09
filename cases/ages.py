"""How much age precision a case or its patient picker shows."""

from patients.ages import Age


def age_range(year_end_age, estimated=False):
    """All possible ages during the collection year. The range is constant across birthdays."""
    if year_end_age is None:
        return ""
    text = "Under 2 years" if year_end_age < 2 else f"{year_end_age - 1}–{year_end_age} years"
    return f"{text} (estimated)" if estimated else text


def displayed_age(row):
    if "age_at_year_end" in row:
        return age_range(row["age_at_year_end"], row["age_estimated"])
    if row["age_value"] is None:
        return ""
    return str(Age(row["age_value"], row["age_unit"], row["age_estimated"]))
