"""A missing hidden revision cannot establish that another person changed the records."""

import pytest

from core.models import AuditEvent
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import main_text, reject

blocks = bench.blocks
slide = bench.slide
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("route", ["reject", "cut", "cut-again", "prepare"])
def test_incomplete_form_never_attributes_a_nonexistent_change_to_a_colleague(
    client,
    supervisor,
    histotechnologist,
    case,
    blocks,
    parts,
    slide,
    he,
    route,
):
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    client.force_login(histotechnologist)
    target = {"reject": slide, "cut-again": slide, "cut": blocks[0], "prepare": parts[0]}[route]
    address = url(route, case.pk, target.pk)
    data = rendered_inputs(client.get(address).content.decode())
    name = "expected_revision" if route == "reject" else "first"
    current = data.pop(name)
    if route == "reject":
        data.update(reason="Example fold.", to_cut_again="yes")
    before = AuditEvent.objects.count()
    page = client.post(address, data)
    assert page.status_code == 200 and AuditEvent.objects.count() == before
    assert rendered_inputs(page.content.decode())[name] == current
    assert page.context["form"].errors
    text = main_text(page)
    assert "Slides were added to" not in text and "was changed by someone else" not in text, text
