"""An overlapping index cannot make a disputed block look like a plain row on retry."""

import pytest

from core.models import AuditEvent
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round6_batch_rows import opened

blocks = bench.blocks
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("alias", ["0000", "00000"])
def test_an_unresolved_block_is_left_at_zero_when_the_redrawn_values_are_submitted(
    client, histotechnologist, case, blocks, he, alias
):
    address, data = opened(client, histotechnologist, case)
    # A1 now has two intact but mutually incompatible instructions: cut two, or leave it for later.
    for field in ("block", "first", "count"):
        data[f"cut-{alias}-{field}"] = "0" if field == "count" else data[f"cut-0-{field}"]
    first = client.post(address, data)
    assert first.status_code == 200 and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()
    assert "incomplete or out of date" in " ".join(first.context["form"].non_field_errors())
    retry_data = rendered_inputs(first.content.decode())
    assert retry_data["cut-1-block"] == str(blocks[1].pk) and retry_data["cut-1-count"] == "4"
    retry = client.post(address, retry_data)
    rows = list(Slide.objects.order_by("block__number", "number").values_list("block_id", "number"))
    audits = AuditEvent.objects.filter(action="slide.cut").count()
    # A clean retry may record the four uncontested slides or refuse until A1 is reconciled.
    if retry.status_code == 302:
        assert rows == [(blocks[1].pk, number) for number in range(1, 5)] and audits == 4, (
            retry_data["cut-0-count"],
            rows,
            audits,
        )
    else:
        assert retry.status_code == 200 and not rows and not audits
