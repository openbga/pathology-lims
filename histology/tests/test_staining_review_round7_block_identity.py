"""A damaged first-cut row cannot change the apparent source of the technician's entry."""

import pytest

from core.models import AuditEvent
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round6_batch_rows import opened

blocks = bench.blocks
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("reverse", [False, True])
def test_a_block_in_a_repeated_identity_field_is_never_described_as_new(
    client, supervisor, case, blocks, he, reverse
):
    address, fields = opened(client, supervisor, case)
    # The real GET had A1=2 and A2=4 after typing. Damage one hidden field with a second
    # identity. The lab has not acquired, cut, or withdrawn any block since that GET.
    a1, a2 = fields["cut-0-block"], fields["cut-1-block"]
    fields["cut-0-block"] = [a2, a1] if reverse else [a1, a2]
    refused = client.post(address, fields)
    assert refused.status_code == 200 and not Slide.objects.exists()
    notice = refused.context["form"].non_field_errors().as_text()
    assert "incomplete or out of date" in notice
    incorrect = [line for line in notice.splitlines() if "Not on the form" in line and "A1" in line]
    regenerated = rendered_inputs(refused.content.decode())
    counts = {
        regenerated[f"cut-{i}-block"]: regenerated[f"cut-{i}-count"]
        for i in range(int(regenerated["cut-TOTAL_FORMS"]))
    }
    shifted = counts.get(a1) == "0" and counts.get(a2) == "2"
    explained = any("A1" in line and "A2" in line for line in notice.splitlines())
    if incorrect or (shifted and not explained):
        # A clear account of the competing identities, or a refusal until they are reconciled,
        # can avoid assigning a quantity to a different source. Capture the result on replay.
        reply = client.post(address, regenerated)
        recorded = list(
            Slide.objects.order_by("block__number", "number").values_list("block__number", "number")
        )
        assert not incorrect and (reply.status_code != 302 and not recorded), (
            "A1 was in the transmitted block identities. The recovery page should preserve "
            "the competing sources and avoid guessing the assignment.",
            notice,
            counts,
            reply.status_code,
            recorded,
            AuditEvent.objects.filter(action="slide.cut").count(),
        )
