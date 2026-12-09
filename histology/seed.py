"""Synthetic histology for the demonstration. The first demonstration case (two skin parts) is
grossed with its blocks and two slides cut from its first block, both stained and the first
checked, so the grossing, slides and staining pages have something to show while its other blocks
wait at microtomy; the second case stays in the grossing queue; the third (one skin part) is
grossed, its slide rejected for a folded section and cut again, and every slide checked, so it is
ready for review. Each step is taken in its own savepoint through the audited services, skipped
when the laboratory's setup refuses it or an earlier run took it.

The third case is accessioned only by a run that creates the demonstration's organizations
(cases.seed), so it appears when a demonstration is seeded from empty, as the hosted
demonstration's daily reset does; running seed_demo again on an older demonstration adds the
first case's staining but no case."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.models import Case

from .models import Grossing
from .services import gross_part

# What the demonstration's grossing says of each part, in letter order: invented text.
EXAMPLES = (
    {
        "description": "Demonstration description. Received in formalin, one tan skin punch, "
        "4 mm in diameter and 3 mm deep. Bisected and submitted entirely.",
        "submission": "entire",
        "tissue_kept": False,
        "inking": "Deep margin inked black.",
        "blocks": ["Bisected punch, both halves"],
    },
    {
        "description": "Demonstration description. Received in formalin, two tan skin punches, "
        "each 3 mm in diameter. Each bisected and submitted entirely.",
        "submission": "entire",
        "tissue_kept": False,
        "inking": "",
        "blocks": ["First punch, bisected", "Second punch, bisected"],
    },
)


def seed_setup(ctx):
    pass


def seed_records(ctx):
    actor = User.objects.filter(username="demo_pathologists_assistant", is_active=True).first()
    if actor is None:
        return
    case = (
        Case.objects.filter(is_demonstration=True, submitter_reference="DEMO-REQ-001")
        .order_by("pk")
        .first()
    )
    if case is None:
        return
    skipped = 0
    for part, example in zip(case.parts.order_by("sequence"), EXAMPLES, strict=False):
        if Grossing.objects.filter(part=part).exists():
            continue  # grossed by an earlier run, or by someone since: nothing to add
        try:
            with transaction.atomic():
                gross_part(
                    actor=actor,
                    case_id=case.pk,
                    part_id=part.pk,
                    description=example["description"],
                    submission=example["submission"],
                    tissue_kept=example["tissue_kept"],
                    inking=example["inking"],
                    blocks=example["blocks"],
                )
        except PermissionDenied, ValidationError:
            skipped += 1
    if skipped and ctx.stdout:
        ctx.stdout.write(
            f"Skipped {skipped} demonstration grossing records: the setup refused them."
        )
    _seed_slides(ctx, case)
    _seed_staining(ctx, case)
    _seed_ready_case(ctx)


def _seed_slides(ctx, case):
    """The first block of the grossed demonstration case cut with the laboratory's default stain,
    so the slides page has slides to show; the case's other blocks stay in the microtomy queue."""
    from catalog.selectors import default_stain

    from .microtomy import Cut, cut_slides
    from .models import Block

    cutter = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    stain = default_stain()
    block = (
        Block.objects.filter(part__case_id=case.pk, withdrawn_at__isnull=True)
        .order_by("part__sequence", "number")
        .first()
    )
    if block is None or block.slides.exists():
        return  # nothing grossed to cut, or cut by an earlier run or by someone since
    if cutter is None or stain is None:
        if ctx.stdout:
            missing = "no active demo_histotechnologist" if cutter is None else "no default stain"
            ctx.stdout.write(f"Skipped the demonstration slides: {missing}.")
        return
    try:
        with transaction.atomic():
            cut_slides(
                actor=cutter,
                case_id=case.pk,
                cuts=[Cut(block.pk, 1, 2)],
                kind="initial",
                stain=stain.pk,
            )
    except PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration slides: the setup refused them.")


def _cutter_and_stain(ctx, what):
    from catalog.selectors import default_stain

    cutter = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    stain = default_stain()
    if cutter is None or stain is None:
        if ctx.stdout:
            missing = "no active demo_histotechnologist" if cutter is None else "no default stain"
            ctx.stdout.write(f"Skipped {what}: {missing}.")
        return None, None
    return cutter, stain


def _step(ctx, what, step):
    """One seeded step in its own savepoint; False when the setup refused it."""
    try:
        with transaction.atomic():
            step()
    except PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write(f"Skipped {what}: the setup refused it.")
        return False
    return True


def _seed_staining(ctx, case):
    """The first case's slides stained, and the first of them checked: one left to check."""
    from .checking import record_checked, record_stained
    from .models import Slide

    slides = list(
        Slide.objects.filter(part__case_id=case.pk, block__isnull=False).order_by(
            "part__sequence", "block__number", "number"
        )[:2]
    )
    if len(slides) < 2 or any(slide.stained_at or slide.rejected_at for slide in slides):
        return  # nothing cut to stain, or stained or rejected by an earlier run or since
    cutter = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    if cutter is None:
        if ctx.stdout:
            ctx.stdout.write(
                "Skipped the demonstration staining: no active demo_histotechnologist."
            )
        return
    if _step(
        ctx,
        "the demonstration staining",
        lambda: record_stained(actor=cutter, case_id=case.pk, slides=[s.pk for s in slides]),
    ):
        _step(
            ctx,
            "the demonstration check",
            lambda: record_checked(actor=cutter, case_id=case.pk, slides=[slides[0].pk]),
        )


READY_CASE_GROSSING = {
    "description": "Demonstration description. Received in formalin, one tan skin shave, "
    "6 by 5 by 1 mm. Trisected and submitted entirely.",
    "submission": "entire",
    "tissue_kept": False,
    "inking": "Deep surface inked blue.",
    "blocks": ["Shave, trisected"],
}
READY_CASE_REJECTION = "Demonstration reason: folded section across the epidermis."


def _seed_ready_case(ctx):
    """The third demonstration case taken to ready for review: grossed with one block, its first
    slide rejected and cut again, and every slide stained and checked."""
    from .checking import record_checked, record_stained, reject_slide
    from .microtomy import Cut, cut_again, cut_slides
    from .models import Block, Slide

    case = (
        Case.objects.filter(is_demonstration=True, submitter_reference="DEMO-REQ-003")
        .order_by("pk")
        .first()
    )
    grosser = User.objects.filter(username="demo_pathologists_assistant", is_active=True).first()
    if case is None or grosser is None:
        return
    part = case.parts.order_by("sequence").first()
    if part is None:
        return
    if not Grossing.objects.filter(part=part).exists():
        example = READY_CASE_GROSSING
        if not _step(
            ctx,
            "the demonstration grossing of the case ready for review",
            lambda: gross_part(
                actor=grosser,
                case_id=case.pk,
                part_id=part.pk,
                description=example["description"],
                submission=example["submission"],
                tissue_kept=example["tissue_kept"],
                inking=example["inking"],
                blocks=example["blocks"],
            ),
        ):
            return
    block = Block.objects.filter(part=part, withdrawn_at__isnull=True).order_by("number").first()
    if block is None or block.slides.exists():
        return  # nothing to cut, or cut by an earlier run or by someone since
    cutter, stain = _cutter_and_stain(ctx, "the demonstration slides of the case ready for review")
    if cutter is None:
        return
    what = "the demonstration slides of the case ready for review"

    def steps():
        cut = [Cut(block.pk, 1, 1)]
        first = cut_slides(actor=cutter, case_id=case.pk, cuts=cut, kind="initial", stain=stain.pk)[
            0
        ]
        record_stained(actor=cutter, case_id=case.pk, slides=[first.pk])
        first = Slide.objects.get(pk=first.pk)
        reject_slide(
            actor=cutter,
            case_id=case.pk,
            slide_id=first.pk,
            expected_revision=first.revision,
            reason=READY_CASE_REJECTION,
            to_cut_again=True,
        )
        again = cut_again(actor=cutter, case_id=case.pk, slide_id=first.pk, first=2, stain=stain.pk)
        record_stained(actor=cutter, case_id=case.pk, slides=[again.pk])
        record_checked(actor=cutter, case_id=case.pk, slides=[again.pk])

    _step(ctx, what, steps)
