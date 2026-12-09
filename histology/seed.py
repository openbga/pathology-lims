"""Synthetic grossing for the demonstration: the first demonstration case (two skin parts) grossed
with its blocks, so the grossing page has something to show; the second stays in the grossing
queue. Each part is grossed in its own savepoint and skipped when the laboratory's setup refuses
it."""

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
