"""Case membership and atomic batch rules include the zero-count rows the page displayed."""

import pytest

from core.models import AuditEvent
from histology.models import Block, Slide
from histology.services import withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests import test_staining_review_round2 as prior
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import cut

blocks = bench.blocks
demo_case = prior.demo_case
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("row", ["cut-meanwhile", "withdrawn-meanwhile", "other-case"])
def test_whole_case_validates_the_identity_and_first_number_of_rows_left_for_later(
    client,
    supervisor,
    histotechnologist,
    case,
    blocks,
    he,
    demo_case,
    row,
):
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    data["cut-0-count"] = "0"
    data["cut-1-count"] = "2"
    if row == "cut-meanwhile":
        cut(supervisor, case, blocks[0], 1, he)
    elif row == "withdrawn-meanwhile":
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=blocks[0].pk,
            expected_revision=blocks[0].revision,
            reason="Empty example cassette.",
        )
    else:
        second_case_block = Block.objects.filter(part__case=demo_case).first()
        assert second_case_block and second_case_block.part.case_id != case.pk
        data["cut-0-block"] = str(second_case_block.pk)
    before = AuditEvent.objects.count()
    response = client.post(address, data)
    assert (
        response.status_code,
        Slide.objects.filter(block=blocks[1]).count(),
        AuditEvent.objects.count() - before,
    ) == (200, 0, 0)
