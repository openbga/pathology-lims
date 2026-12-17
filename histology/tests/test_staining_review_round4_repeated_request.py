"""Repeat the actual request that produced the retired Send back page."""

import pytest

from cases.status import status_of
from core.models import AuditEvent
from histology.models import SendBack
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import REASON, button, cut, finish

blocks = bench.blocks
ready = bench.ready
slide = bench.slide
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("finish_by", ["reject", "check"])
def test_refreshing_the_request_that_returned_retired_requires_a_new_ready_reading(
    client,
    pathologist,
    supervisor,
    case,
    ready,
    blocks,
    he,
    finish_by,
):
    address = url("send-back", case.pk)
    client.force_login(pathologist)
    opened = client.get(address)
    assert button(opened, "Send back to histology")
    post = {**rendered_inputs(opened.content.decode()), "reason": REASON}
    extra = cut(supervisor, case, blocks[0], 2, he)
    retired = client.post(address, post)
    assert retired.status_code == 200 and retired.context["case"].status == "in_histology"
    assert not button(retired, "Send back to histology")
    assert not rendered_inputs(retired.content.decode()).get("seen_handoffs")
    finish(supervisor, case, extra, finish_by)
    assert status_of(supervisor, case) == "ready_for_review"
    before = AuditEvent.objects.filter(action="case.sent_back").count()
    # Reloading a POST response repeats the body that produced it, without reading new inputs.
    client.post(address, post)
    assert (
        SendBack.objects.filter(case=case).count(),
        AuditEvent.objects.filter(action="case.sent_back").count(),
    ) == (0, before)
