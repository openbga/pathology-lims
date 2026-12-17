"""Reservation arithmetic, serialisation, release and scope under ordinary bench operations."""

import pytest

from catalog.selectors import current_revision
from core.models import AuditEvent
from histology.microtomy import (
    MAX_SLIDE_NUMBER,
    Cut,
    cut_again,
    cut_slides,
    prepare_from_part,
    waiting,
)
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_staining_review_round3_redraw import reject
from histology.tests.test_staining_review_round4_number_limit import fill_source

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


def ordinary(actor, case, block, part, first, stain, count=1):
    if block is not None:
        return cut_slides(
            actor=actor,
            case_id=case.pk,
            cuts=[Cut(block.pk, first, count)],
            kind="initial",
            stain=stain.pk,
        )
    return prepare_from_part(
        actor=actor,
        case_id=case.pk,
        part_id=part.pk,
        first=first,
        kind="touch",
        count=count,
        stain=stain.pk,
    )


@pytest.mark.parametrize("block_source", [True, False])
@pytest.mark.parametrize("competition", ["reject-versus-ordinary", "two-rejections"])
def test_concurrent_decisions_can_spend_the_last_number_only_once(
    case,
    supervisor,
    histotechnologist,
    parts,
    blocks,
    he,
    block_source,
    competition,
):
    part = parts[0]
    block = blocks[0] if block_source else None
    fill_source(part, block, current_revision(he), supervisor, 1, MAX_SLIDE_NUMBER - 1)
    source = Slide.objects.filter(part=part, block=block)
    first = source.get(number=1)
    second = source.get(number=2)

    def first_job():
        return reject(bench.fresh(supervisor), case, first, replace=True)

    def second_job():
        actor = bench.fresh(histotechnologist)
        if competition == "two-rejections":
            return reject(actor, case, second, replace=True)
        return ordinary(actor, case, block, part, MAX_SLIDE_NUMBER, he)

    outcomes = bench.race([first_job, second_job])
    assert sorted(bench.kinds(outcomes)) == ["ok", "refused"]
    pending = list(source.filter(rejected_at__isnull=False, replacement__isnull=True))
    assert waiting(part.pk, block.pk if block else None) == len(pending)
    if competition == "two-rejections":
        assert len(pending) == 1
    if pending:
        linked = cut_again(
            actor=supervisor,
            case_id=case.pk,
            slide_id=pending[0].pk,
            first=MAX_SLIDE_NUMBER,
            stain=he.pk,
        )
        assert linked.replaces_id == pending[0].pk
        assert AuditEvent.objects.filter(action="slide.cut_again").count() == 1
    assert source.count() == MAX_SLIDE_NUMBER
    assert waiting(part.pk, block.pk if block else None) == 0


@pytest.mark.parametrize("block_source", [True, False])
def test_each_pending_recut_uses_one_number_from_its_source_only(
    case,
    supervisor,
    parts,
    blocks,
    he,
    block_source,
):
    part = parts[0]
    block = blocks[0] if block_source else None
    key = block.pk if block else None
    fill_source(part, block, current_revision(he), supervisor, 1, MAX_SLIDE_NUMBER - 3)
    source = Slide.objects.filter(part=part, block=block)
    first, second = [source.get(number=i) for i in (1, 2)]
    for slide in (first, second):
        reject(supervisor, case, slide, replace=True)
    assert waiting(part.pk, key) == 2

    # This same part's other source and a block on the same part each get independent numbers.
    sibling = None if block_source else blocks[0]
    sibling_slide = ordinary(supervisor, case, sibling, part, 1, he)[0]
    reject(supervisor, case, sibling_slide, replace=True)
    other = ordinary(supervisor, case, blocks[1], part, 1, he)[0]
    reject(supervisor, case, other, replace=True)
    assert waiting(part.pk, key) == 2

    replacement = cut_again(
        actor=supervisor,
        case_id=case.pk,
        slide_id=first.pk,
        first=MAX_SLIDE_NUMBER - 2,
        stain=he.pk,
    )
    assert replacement.replaces_id == first.pk and waiting(part.pk, key) == 1
    result = ordinary(supervisor, case, block, part, MAX_SLIDE_NUMBER - 1, he)
    assert result[0].number == MAX_SLIDE_NUMBER - 1
    replacement = cut_again(
        actor=supervisor, case_id=case.pk, slide_id=second.pk, first=MAX_SLIDE_NUMBER, stain=he.pk
    )
    assert replacement.replaces_id == second.pk and waiting(part.pk, key) == 0
    assert waiting(part.pk, sibling.pk if sibling else None) == 1
    assert waiting(part.pk, blocks[1].pk) == 1
