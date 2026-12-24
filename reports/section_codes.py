"""Changes to the laboratory's code for each section of a report version's data copy
(reports.data_copy).

Who: the reference lists' keepers (catalog.permissions), checked again on the account as the change
holds it. The change then holds the laboratory row, which every signature shares from before it
takes its version's id until it commits (reports.content.hold_sources). So no version is being
signed while a set is saved, and the set starts after the newest version there is. The database
checks the same (migration 0027). Each save adds a set, with its reason and an audit event, and
refuses one that changes nothing or that follows a page drawn before another save.
"""

import re

from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from django.db import transaction
from django.db.models import Max

from catalog.services import NO_CHANGE, _held_keeper, _reason, _text
from codes.models import address_format
from core.audit import record_event
from core.models import Lab

from .data_copy import SECTIONS
from .models import (
    SECTION_CODE_MAX,
    SECTION_REASON_MAX,
    SECTION_SYSTEM_MAX,
    ReportVersion,
    SectionCodes,
)

CHANGED = "The section codes changed. Reload the page and review the current codes."
NO_LABORATORY = "The laboratory is not set up yet. Run setup_lab first."
CODE_FORM = "Write the code without spaces."


def current():
    """The latest set, which the next signed version will carry, or None for none."""
    return SectionCodes.objects.order_by("-revision").first()


def _system(value):
    value = _text("system", value).strip()
    if value:
        try:
            MaxLengthValidator(SECTION_SYSTEM_MAX)(value)
            address_format(value)
        except ValidationError as exc:
            raise ValidationError({"system": exc.messages}) from None
    return value


def _codes(values):
    if not isinstance(values, dict) or set(values) - set(SECTIONS):
        raise ValidationError("Choose sections from the list.")
    kept, problems = {}, {}
    for key in SECTIONS:
        code = _text(key, values.get(key, "")).strip()
        if len(code) > SECTION_CODE_MAX:
            problems[key] = f"Keep the code to {SECTION_CODE_MAX} characters."
        elif re.search(r"\s", code):
            problems[key] = CODE_FORM
        elif code:
            kept[key] = code
    if problems:
        raise ValidationError(problems)
    return kept


def _facts(row):
    return {"system": row.system, "codes": row.codes}


@transaction.atomic
def save_section_codes(*, actor, expected_revision, system, codes, reason):
    """Save the code system's address and the code of each section, for the versions signed from
    now on. `codes`: {section key: code}, a blank or absent one for a section without a code.
    `expected_revision`: the revision the page showed, 0 for none."""
    actor = _held_keeper(actor)
    system, codes, reason = _system(system), _codes(codes), _reason(reason)
    if len(reason) > SECTION_REASON_MAX:
        raise ValidationError({"reason": f"Keep the reason to {SECTION_REASON_MAX:,} characters."})
    if Lab.objects.select_for_update().filter(pk=1).first() is None:
        raise ValidationError(NO_LABORATORY)
    # New statements, after the lock: what is committed.
    before = current()
    if type(expected_revision) is not int or expected_revision != (
        before.revision if before else 0
    ):
        raise ValidationError(CHANGED, code="changed")
    after = SectionCodes(
        revision=expected_revision + 1,
        system=system,
        codes=codes,
        after_version=ReportVersion.objects.aggregate(newest=Max("pk"))["newest"] or 0,
        reason=reason,
        saved_by=actor,
    )
    if _facts(after) == (_facts(before) if before else {"system": "", "codes": {}}):
        raise ValidationError(NO_CHANGE)
    after.save(force_insert=True)
    record_event(
        actor=actor,
        action="sectioncodes.saved",
        obj=after,
        before=_facts(before) if before else None,
        after=_facts(after),
        reason=reason,
    )
    return after
