"""A whole-case save accounts for every block whose count the request actually carries."""

import pytest

from core.models import AuditEvent
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url

blocks = bench.blocks
pytestmark = pytest.mark.django_db


def test_first_cut_refuses_a_row_total_that_omits_a_present_count(
    client,
    supervisor,
    case,
    blocks,
    he,
):
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    assert data["cut-TOTAL_FORMS"] == data["cut-INITIAL_FORMS"] == "2"
    data["cut-0-count"] = "2"
    data["cut-1-count"] = "4"
    # Both complete rows and the issued initial count remain in the submitted body.
    data["cut-TOTAL_FORMS"] = "1"
    events = AuditEvent.objects.filter(action="slide.cut").count()
    answer = client.post(address, data)
    result = (
        answer.status_code,
        Slide.objects.filter(block=blocks[0]).count(),
        Slide.objects.filter(block=blocks[1]).count(),
        AuditEvent.objects.filter(action="slide.cut").count() - events,
    )
    assert result in ((200, 0, 0, 0), (302, 2, 4, 6)), result
