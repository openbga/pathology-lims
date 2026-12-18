"""Only full, canonical machine-readable identifiers. Keep local staining shortcuts separate."""

import re
from dataclasses import dataclass

from django.views.decorators.debug import sensitive_variables

from cases.models import Part
from cases.numbering import format_number
from cases.selectors import case_records
from histology.microtomy import MAX_SLIDE_NUMBER
from histology.models import Block, Slide, block_label, slide_label
from histology.services import MAX_BLOCK_NUMBER

from .models import Kind

# Three prefix letters, year, a ten-digit sequence, ZZ, two positive smallints and separators.
MAX_LENGTH = len("ABC99-2147483647-ZZ32767-32767")
_IDENTIFIER = re.compile(
    r"([A-Z]{1,3})([0-9]{2})-([0-9]{6,10})"
    r"(?:-([A-Z]{1,2})([1-9][0-9]{0,4})?(?:-([1-9][0-9]{0,4}))?)?"
)


@dataclass(frozen=True)
class Identifier:
    number: str
    designator: str | None
    block: int | None
    slide: int | None


@sensitive_variables()
def parse(text):
    if not isinstance(text, str) or len(text) > MAX_LENGTH:
        return None
    found = _IDENTIFIER.fullmatch(text)
    if found is None:
        return None
    prefix, year, digits, designator, block, slide = found.groups()
    sequence = int(digits)
    number = format_number(prefix, int(year), sequence)
    if not 1 <= sequence < 2**31 or number != f"{prefix}{year}-{digits}":
        return None
    if block and int(block) > MAX_BLOCK_NUMBER or slide and int(slide) > MAX_SLIDE_NUMBER:
        return None
    return Identifier(
        number, designator, int(block) if block else None, int(slide) if slide else None
    )


@dataclass(frozen=True)
class Item:
    """An authorized identifier, plus routing keys and the originating access-note key."""

    kind: Kind
    pk: int
    identifier: str
    case_id: int
    is_demonstration: bool
    cancelled: bool
    patient_id: int


def case_keys(scope):
    return scope.values_list(
        "pk", "number", "revision", "patient_id", "is_demonstration", "cancelled_at", named=True
    )


def item_for(case, part=None, block=None, slide=None):
    if slide:
        kind = Kind.SLIDE
        pk = slide.pk
        identifier = slide_label(
            case.number, part.designator, block.number if block else None, slide.number
        )
    elif block:
        kind = Kind.BLOCK
        pk = block.pk
        identifier = block_label(case.number, part.designator, block.number)
    elif part:
        kind, pk, identifier = Kind.PART, part.pk, part.label
    else:
        kind, pk, identifier = Kind.CASE, case.pk, case.number
    return Item(
        kind,
        pk,
        identifier,
        case.pk,
        case.is_demonstration,
        case.cancelled_at is not None,
        case.patient_id,
    )


@sensitive_variables()
def resolve(user, identifier):
    """Look up a historical identifier, including inactive material. Never use a received label."""
    scope = case_records(user)
    key = parse(identifier)
    if key is None:
        return None
    case = case_keys(scope).filter(number=key.number).first()
    if not case:
        return None
    part = block = slide = None
    if key.designator:
        part = (
            Part.objects.filter(case_id=case.pk, designator=key.designator)
            .select_related("case")
            .only("designator", "containers", "case__number")
            .first()
        )
        if not part or (part.containers is None and not key.block and not key.slide):
            return None
    if key.block:
        block = Block.objects.filter(part=part, number=key.block).only("number").first()
        if not block:
            return None
    if key.slide:
        slide = (
            Slide.objects.filter(part=part, block=block, number=key.slide).only("number").first()
        )
        if not slide:
            return None
    item = item_for(case, part, block, slide)
    return item if item.identifier == identifier else None
