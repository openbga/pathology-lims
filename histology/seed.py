"""Synthetic grossing for the demonstration: the first demonstration case (two skin parts) grossed
with its blocks and two slides cut from its first block, so the grossing and slides pages have
something to show; the second case stays in the grossing queue. Each part is grossed, and the
slides cut, in its own savepoint, skipped when the laboratory's setup refuses it or an earlier run
made it."""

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
