"""Synthetic work awaiting screening, confirmation and personal release. Nothing is signed."""

from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.models import User
from cases.days import laboratory_date
from cases.seed import (
    DEMO_CONFIRMATION,
    DEMO_NONGYN_CASE,
    DEMO_NONGYN_SOURCE,
    DEMO_RELEASE,
    demo_cases,
)
from catalog.gynecology import create_choice, decide_authority
from catalog.models import GynecologyKind
from catalog.selectors import current_revision, default_stain
from core import demo
from core.models import Lab
from histology.cytology import preparation_options, record_direct
from histology.models import Slide
from histology.seed import finish_demo_slides

from .parts import part_records, record_part
from .primary import record_primary, review
from .screening import preparations, record_screening
from .workload import assess_limit, declare_day, save_policy

VOLUME = "45.00"
ADEQUACY = "Example adequacy entry for the demonstration."


def seed_setup(ctx):
    staff = ctx.created.get("staff")
    if not staff or not demo.is_sealed(Lab.objects.get()):
        return
    keeper = staff["supervisor"]
    decide_authority(
        actor=keeper,
        user_id=staff["cytotechnologist"].pk,
        expected_revision=0,
        granted=True,
        reason="Personal release example for the synthetic laboratory.",
    )
    adequacy = create_choice(
        actor=keeper, kind=GynecologyKind.ADEQUACY, code="DEMO-A", wording="Demo adequacy A"
    ).revisions.get()
    confirmation = create_choice(
        actor=keeper, kind=GynecologyKind.INTERPRETATION, code="DEMO-I", wording="Demo category I"
    ).revisions.get()
    release = create_choice(
        actor=keeper,
        kind=GynecologyKind.INTERPRETATION,
        code="DEMO-II",
        wording="Demo category II",
        is_negative=True,
        allow_release=True,
    ).revisions.get()
    ctx.created["gynecology"] = {
        DEMO_CONFIRMATION: (confirmation.pk, adequacy.pk),
        DEMO_RELEASE: (release.pk, adequacy.pk),
    }
    _workload_example(staff)


def _workload_example(staff):
    screener = staff["cytotechnologist"]
    reason = "Example value for the synthetic demonstration."
    save_policy(
        actor=staff["admin"], maximum=100, review_months=6, expected_revision=0, reason=reason
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        today = laboratory_date(cursor.fetchone()[0])
    assess_limit(
        actor=staff["pathologist"],
        user_id=screener.pk,
        limit=64,
        assessed_on=today,
        expected_revision=0,
        reason=reason,
    )
    declare_day(
        actor=screener,
        day=today,
        hours=Decimal("6.00"),
        expected_revision=0,
        note="Example hours for the synthetic demonstration.",
        reason=reason,
    )


def seed_records(ctx):
    if "gynecology" in ctx.created:
        _gynecology_examples(ctx)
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


def _gynecology_examples(ctx):
    staff = ctx.created["staff"]
    screener = staff["cytotechnologist"]
    choices = ctx.created["gynecology"]
    cases = demo_cases(choices)
    stain = default_stain()
    if stain is None:
        return
    for key, (interpretation, adequacy) in choices.items():
        case = cases.get(key)
        receipt = ctx.created.get("cases", {}).get(key)
        if case is None or receipt is None or case.pk != receipt.pk or case.revision != 1:
            continue
        try:
            with transaction.atomic():
                (part,) = preparation_options(screener, case.pk).values()
                if part.first_slide != 1 or not part.direct_kind:
                    continue
                slide = record_direct(
                    actor=screener,
                    case_id=case.pk,
                    part_id=part.part_id,
                    evidence=part.direct_evidence,
                    kind=part.direct_kind,
                    stain_revision_id=current_revision(stain).pk,
                )
                finish_demo_slides(staff["histotechnologist"], case.pk, [slide])
                record_primary(
                    actor=screener,
                    case_id=case.pk,
                    evidence=review(screener, case.pk).evidence,
                    interpretation_id=interpretation,
                    adequacies={part.part_id: adequacy},
                )
        except PermissionDenied, ValidationError:
            if ctx.stdout:
                ctx.stdout.write(f"Skipped demonstration screening for {key}.")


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
