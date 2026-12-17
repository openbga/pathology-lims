"""A page opened before a replacement is requested cannot spend its reserved last number."""

import pytest

from catalog.selectors import current_revision
from core.models import AuditEvent
from histology.microtomy import MAX_SLIDE_NUMBER, waiting
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, reject
from histology.tests.test_staining_review_round4_number_limit import fill_source

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_real_page_opened_before_a_rejection_cannot_spend_the_reserved_number(
    client, case, supervisor, histotechnologist, parts, blocks, he, route
):
    part = parts[0]
    block = blocks[0] if route == "cut" else None
    fill_source(part, block, current_revision(he), supervisor, 1, MAX_SLIDE_NUMBER - 1)
    source = Slide.objects.filter(part=part, block=block)
    target = source.get(number=1)
    client.force_login(histotechnologist)
    url_cut = url(route, case.pk, block.pk if block else part.pk)
    label = "Record slides" if block else "Record preparations"
    opened = client.get(url_cut)
    original = rendered_inputs(opened.content.decode())
    assert button(opened, label) and original["first"] == str(MAX_SLIDE_NUMBER)
    reject(supervisor, case, target, replace=True)
    before = AuditEvent.objects.filter(action="slide.cut").count()
    for reply in [
        client.get(url_cut),
        client.post(url_cut, original),
        client.post(url_cut, original),
    ]:
        assert reply.status_code == 200 and not button(reply, label)
        assert not rendered_inputs(reply.content.decode()).get("first")
    assert AuditEvent.objects.filter(action="slide.cut").count() == before
    assert not source.filter(number=MAX_SLIDE_NUMBER).exists()
    recut = url("cut-again", case.pk, target.pk)
    offered = client.get(recut)
    fields = rendered_inputs(offered.content.decode())
    assert button(offered, "Record the slide") and fields["first"] == str(MAX_SLIDE_NUMBER)
    assert client.post(recut, fields).status_code == 302
    assert source.get(number=MAX_SLIDE_NUMBER).replaces_id == target.pk
    assert waiting(part.pk, block.pk if block else None) == 0
