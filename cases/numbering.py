"""Case numbers: the case type's prefix, the two-digit year of the day the case is accessioned (in
the laboratory's time zone), a hyphen and a six-digit sequence that starts again each year:
S26-000123 (open decision 1 of the roadmap, its default).

The sequence comes from a counter row per prefix and two-digit year (CaseNumberCounter, key
"S26"), taken with core.numbering.next_number in the transaction that saves the case, so a number
is issued only when its case commits and is never given twice. A prefix's numbers of 2126 go on
from its 2026 series instead of repeating them, since both years read 26.

The caller holds the case type's row FOR SHARE while it takes the number (catalog.usage): a prefix
change waits for the case and then sees it, and a number taken after a prefix change reads the new
prefix.
"""

from core.numbering import next_number

from .days import laboratory_date
from .models import NUMBER_DIGITS, CaseNumberCounter


def format_number(prefix, year, sequence):
    """A case number as printed: S26-000123 (more digits once a year passes 999999 cases)."""
    return f"{prefix}{year % 100:02d}-{sequence:0{NUMBER_DIGITS}d}"


def take_number(prefix, moment):
    """(year, sequence, number) for a case of the case type with `prefix` accessioned at
    `moment` (an aware instant): the next sequence of that prefix's series for the year."""
    year = laboratory_date(moment).year
    sequence = next_number(CaseNumberCounter, f"{prefix}{year % 100:02d}")
    return year, sequence, format_number(prefix, year, sequence)
