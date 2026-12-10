"""Concurrent valid whole-case cuts check zero rows under the same case lock as positive rows."""

import pytest

from core.models import AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide
from histology.services import gross_part, withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("overlap", ["shared-zero", "crossed-positive-and-zero"])
@pytest.mark.parametrize("repetition", range(3))
def test_reverse_order_cut_batches_serialize_zero_rows_without_losing_valid_saves(
    client, supervisor, histotechnologist, case, parts, blocks, he, overlap, repetition
):
    gross_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[1].pk,
        description="Example part B.",
        submission="entire",
        tissue_kept=False,
        blocks=["Example block"],
    )
    a, spare = blocks
    b = Block.objects.get(part=parts[1], number=1)
    if overlap == "shared-zero":
        earlier = [Cut(a.pk, 1, 2), Cut(spare.pk, 1, 0)]
        later = [Cut(spare.pk, 1, 0), Cut(b.pk, 1, 3)]
    else:
        earlier = [Cut(a.pk, 1, 2), Cut(b.pk, 1, 0)]
        later = [Cut(b.pk, 1, 3), Cut(a.pk, 1, 0)]

    def save(actor, rows):
        return cut_slides(
            actor=bench.fresh(actor), case_id=case.pk, cuts=rows, kind="initial", stain=he.pk
        )

    results = bench.race(
        [lambda: save(histotechnologist, earlier), lambda: save(supervisor, later)]
    )
    kinds = bench.kinds(results)
    if overlap == "shared-zero":
        assert kinds == ["ok", "ok"]
        assert [Slide.objects.filter(block=block).count() for block in (a, b, spare)] == [2, 3, 0]
    else:
        assert sorted(kinds) == ["ok", "refused"]
        refused = kinds.index("refused")
        assert "Slides were added" in str(results[refused][1])
        assert Slide.objects.count() == (2 if refused == 1 else 3)
        # The refused colleague gets the current rows; that page can record the other block.
        client.force_login(supervisor)
        address = url("cut-case", case.pk)
        body = rendered_inputs(client.get(address).content.decode())
        wanted, count = (a.pk, 2) if refused == 0 else (b.pk, 3)
        for i in range(int(body["cut-TOTAL_FORMS"])):
            body[f"cut-{i}-count"] = str(count) if body[f"cut-{i}-block"] == str(wanted) else "0"
        assert client.post(address, body).status_code == 302
        assert [Slide.objects.filter(block=block).count() for block in (a, b, spare)] == [2, 3, 0]
    assert AuditEvent.objects.filter(action="slide.cut").count() == Slide.objects.count() == 5


@pytest.mark.parametrize("repetition", range(3))
def test_withdrawal_can_follow_a_zero_count_or_prevent_the_entire_concurrent_batch(
    supervisor, histotechnologist, case, blocks, he, repetition
):
    first, other = blocks

    def batch():
        return cut_slides(
            actor=bench.fresh(histotechnologist),
            case_id=case.pk,
            cuts=[Cut(other.pk, 1, 2), Cut(first.pk, 1, 0)],
            kind="initial",
            stain=he.pk,
        )

    def withdraw():
        return withdraw_block(
            actor=bench.fresh(supervisor),
            case_id=case.pk,
            block_id=first.pk,
            expected_revision=first.revision,
            reason="Synthetic cassette empty.",
        )

    results = bench.race([batch, withdraw])
    assert results[1][0] == "ok"
    verdict, error_or_slides = results[0]
    if verdict == "refused":
        assert "withdrawn" in str(error_or_slides)
    expected = 0 if verdict == "refused" else 2
    first.refresh_from_db()
    assert first.withdrawn_at and not Slide.objects.filter(block=first).exists()
    assert Slide.objects.filter(block=other).count() == expected
    assert AuditEvent.objects.filter(action="slide.cut").count() == expected
