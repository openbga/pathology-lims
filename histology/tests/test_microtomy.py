"""Cutting slides from blocks and making preparations from a part (histology.microtomy)."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from core.models import AuditEvent
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.models import Block, Slide
from histology.services import withdraw_block


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


def numbers(block):
    return list(block.slides.order_by("number").values_list("number", flat=True))


def test_slides_are_numbered_in_order_within_their_block(histotechnologist, case, blocks):
    made = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 2), Cut(blocks[1].pk, 1, 1)],
        kind="unstained",
    )
    assert [(slide.block_id, slide.number) for slide in made] == [
        (blocks[0].pk, 1),
        (blocks[0].pk, 2),
        (blocks[1].pk, 1),
    ]
    assert all(slide.cut_by == histotechnologist for slide in made)
    assert AuditEvent.objects.filter(action="slide.cut").count() == 3
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[0].pk, 3, 1)], kind="unstained"
    )
    assert numbers(blocks[0]) == [1, 2, 3]


def test_moved_numbers_are_refused(histotechnologist, case, blocks):
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained"
    )
    with pytest.raises(ValidationError, match="A1-2, not A1-1"):
        cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="unstained",
        )
    assert numbers(blocks[0]) == [1]


def test_a_block_of_another_case_or_withdrawn_is_refused(
    histotechnologist, assistant, case, blocks, accessioner, accession_args
):
    from cases.services import accession_case

    other = accession_case(actor=accessioner, **accession_args())
    with pytest.raises(ValidationError, match="not in this case"):
        cut_slides(
            actor=histotechnologist,
            case_id=other.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="unstained",
        )
    withdraw_block(
        actor=assistant, case_id=case.pk, block_id=blocks[1].pk, expected_revision=1, reason="x"
    )
    with pytest.raises(ValidationError, match="withdrawn"):
        cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(blocks[1].pk, 1, 1)],
            kind="unstained",
        )
    assert not Slide.objects.exists()


def test_a_block_with_a_slide_cannot_be_withdrawn(histotechnologist, assistant, case, blocks):
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained"
    )
    with pytest.raises(ValidationError, match="slides cut from it"):
        withdraw_block(
            actor=assistant,
            case_id=case.pk,
            block_id=blocks[0].pk,
            expected_revision=1,
            reason="Wrong",
        )


def test_part_preparations_are_numbered_apart(histotechnologist, case, parts, blocks):
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained"
    )
    with pytest.raises(ValidationError, match="Choose the stain"):
        prepare_from_part(
            actor=histotechnologist,
            case_id=case.pk,
            part_id=parts[0].pk,
            first=1,
            count=1,
            kind="touch",
        )
    with pytest.raises(ValidationError, match="kind"):
        prepare_from_part(
            actor=histotechnologist,
            case_id=case.pk,
            part_id=parts[0].pk,
            first=1,
            count=1,
            kind="unstained",
        )


def test_only_histotechnologists_and_supervisors_cut(assistant, pathologist, case, blocks):
    for actor in (assistant, pathologist):
        with pytest.raises(PermissionDenied):
            cut_slides(
                actor=actor, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained"
            )
