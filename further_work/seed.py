"""Unsigned further-work examples for a fresh, sealed demonstration case."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.seed import demo_cases
from cases.status import status_of
from catalog.selectors import current_revision, default_stain
from core import demo
from core.models import Lab
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide, SlideKind
from histology.seed import finish_demo_slides
from histology.status import READY_FOR_REVIEW
from signout.services import take_case

from . import selectors, services
from .models import Kind

CASE_REFERENCE = "DEMO-REQ-017"


def seed_setup(ctx):
    # Setup runs before accession. Keep existing cases as visitors left them, including
    # a case from the last release that has ordinary histology and no further work yet.
    ctx.created["further_work"] = demo.is_sealed(Lab.objects.get()) and not demo_cases(
        (CASE_REFERENCE,)
    )


def seed_records(ctx):
    if not ctx.created.get("further_work"):
        return
    case = demo_cases((CASE_REFERENCE,)).get(CASE_REFERENCE)
    if case is None:
        return

    accounts = {
        user.username: user
        for user in User.objects.filter(
            username__in=("demo_histotechnologist", "demo_pathologist"), is_active=True
        )
    }
    cutter = accounts.get("demo_histotechnologist")
    pathologist = accounts.get("demo_pathologist")
    stain = default_stain()
    if not (cutter and pathologist and stain):
        return
    try:
        with transaction.atomic():
            _examples(case.pk, cutter, pathologist, stain)
    except PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration further work: the setup refused it.")


def _place(actor, case_id, block, kind, reason, revision_id=None):
    review = selectors.options(actor, case_id)
    if review is None or review.signed:
        raise ValidationError("The demonstration case is unavailable for further work.")
    return services.place(
        actor=actor,
        case_id=case_id,
        token=review.token,
        source=f"block:{block}",
        kind=kind,
        reason=reason,
        revision_id=revision_id,
    )


def _examples(case_id, cutter, pathologist, stain):
    blocks = dict(
        Block.objects.filter(part__case_id=case_id, part__sequence=1).values_list("number", "pk")
    )
    revision = current_revision(stain)
    if set(blocks) != {1, 2} or revision is None:
        raise ValidationError("The demonstration material or stain is unavailable.")
    cut_slides(
        actor=cutter,
        case_id=case_id,
        cuts=[Cut(blocks[2], 1, 1)],
        kind=SlideKind.INITIAL,
        stain=stain.pk,
    )
    slides = (
        Slide.objects.filter(part__case_id=case_id).select_related("stain_revision").order_by("pk")
    )
    finish_demo_slides(cutter, case_id, slides)
    take_case(actor=pathologist, case_id=case_id, seen=None)

    order = _place(
        pathologist,
        case_id,
        blocks[1],
        Kind.UNSTAINED,
        "Demonstration request. Keep one unstained slide with the reviewed work.",
    )
    detail = selectors.detail(cutter, case_id, order.pk)
    if detail is None or "produce" not in detail.tokens:
        raise ValidationError("The demonstration output cannot be recorded.")
    services.produce(
        actor=cutter, case_id=case_id, order_id=order.pk, token=detail.tokens["produce"]
    )
    if status_of(pathologist, case_id) != READY_FOR_REVIEW:
        raise ValidationError("The demonstration case did not return to ready for review.")

    _place(
        pathologist,
        case_id,
        blocks[2],
        Kind.LEVEL,
        "Demonstration request. Review one additional level from block A2.",
        revision.pk,
    )
