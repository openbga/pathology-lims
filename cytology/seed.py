"""One screened smear and one cell block waiting for a visitor to screen."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.seed import DEMO_NONGYN_CASE, DEMO_NONGYN_SOURCE, demo_cases
from core import demo
from core.models import Lab
from histology.models import Slide
from histology.seed import finish_demo_slides

from .parts import part_records, record_part
from .screening import preparations, record_screening

VOLUME = "45.00"
ADEQUACY = "Example adequacy entry for the demonstration."


def seed_setup(ctx):
    pass


def seed_records(ctx):
    new = ctx.created.get("cases", {}).get(DEMO_NONGYN_CASE)
    slide_ids = ctx.created.get("cytology_slides")
    if new is None or not slide_ids or not demo.is_sealed(Lab.objects.get()):
        return
    case = demo_cases((DEMO_NONGYN_CASE,)).get(DEMO_NONGYN_CASE)
    if case is None or case.pk != new.pk or case.revision != 1:
        return

    accounts = User.objects.filter(is_active=True).in_bulk(
        ("demo_cytotechnologist", "demo_histotechnologist"), field_name="username"
    )
    screener = accounts.get("demo_cytotechnologist")
    cutter = accounts.get("demo_histotechnologist")
    if screener is None or cutter is None:
        return
    try:
        with transaction.atomic():
            _example(case.pk, slide_ids, screener, cutter)
    except PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration screening: the setup refused it.")


def _example(case_id, slide_ids, screener, cutter):
    parts = part_records(screener, case_id)
    if len(parts) != 1:
        raise ValidationError("The demonstration part is unavailable.")
    (part,) = parts
    if (
        not part.evidence
        or part.history
        or part.part_revision != 1
        or part.site_text != DEMO_NONGYN_SOURCE
    ):
        raise ValidationError("The demonstration part has changed.")
    slides = list(
        Slide.objects.filter(part_id=part.part_id).select_related("stain_revision").order_by("pk")
    )
    if {slide.pk for slide in slides} != set(slide_ids):
        raise ValidationError("The demonstration slides have changed.")

    record_part(
        actor=screener,
        case_id=case_id,
        part_id=part.part_id,
        evidence=part.evidence,
        volume=VOLUME,
        adequacy=ADEQUACY,
    )
    finish_demo_slides(cutter, case_id, slides)
    rows = preparations(screener, case_id)
    if [row.code for row in rows] != ["A-1", "A1"] or any(
        not row.evidence or row.history for row in rows
    ):
        raise ValidationError("The demonstration preparations are unavailable.")
    smear, _cell_block = rows
    record_screening(
        actor=screener,
        case_id=case_id,
        slide_id=smear.slide_id,
        evidence=smear.evidence,
        notes="Synthetic demonstration screening record.",
    )
