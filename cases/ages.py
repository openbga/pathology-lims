"""How much age precision a case or its patient picker shows."""

from patients.ages import Age


def range_upper_years(collection_year, birth_year):
    """The upper whole-year age shown to staff. The two youngest cohorts share one band."""
    return max(1, collection_year - birth_year) if birth_year is not None else None


def age_range(upper_years, estimated=False):
    """All possible ages during the collection year. The range is constant across birthdays."""
    if upper_years is None:
        return ""
    text = "Under 2 years" if upper_years < 2 else f"{upper_years - 1}–{upper_years} years"
    return f"{text} (estimated)" if estimated else text


def displayed_age(row):
    if "age_range_upper_years" in row:
        return age_range(row["age_range_upper_years"], row["age_estimated"])
    if row["age_value"] is None:
        return ""
    return str(Age(row["age_value"], row["age_unit"], row["age_estimated"]))
