"""Exercise the real slide-number ceiling with sequential PostgreSQL fixture rows."""

import pytest

from catalog.selectors import current_revision
from histology.microtomy import MAX_SLIDE_NUMBER, NUMBERS_FULL
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, main_text, reject

blocks = bench.blocks
slide = bench.slide
pytestmark = pytest.mark.django_db


def fill_source(part, block, stain, actor, first, last):
    for start in range(first, last + 1, 500):
        Slide.objects.bulk_create(
            [
                Slide(
                    part=part,
                    block=block,
                    number=number,
                    kind="initial" if block else "touch",
                    stain_revision=stain,
                    cut_by=actor,
                )
                for number in range(start, min(start + 500, last + 1))
            ]
        )


@pytest.mark.parametrize("route", ["cut", "prepare", "cut-again"])
def test_a_full_source_never_offers_an_unrecordable_number(
    client,
    supervisor,
    histotechnologist,
    case,
    parts,
    blocks,
    slide,
    he,
    route,
):
    part = parts[0]
    block = None if route == "prepare" else blocks[0]
    revision = current_revision(he)
    source = Slide.objects.filter(part=part, block=block)
    fill_source(part, block, revision, supervisor, source.count() + 1, MAX_SLIDE_NUMBER - 1)
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    target = {"cut": blocks[0], "prepare": part, "cut-again": slide}[route]
    address = url(route, case.pk, target.pk)
    action = {
        "cut": "Record slides",
        "prepare": "Record preparations",
        "cut-again": "Record the slide",
    }[route]
    client.force_login(histotechnologist)
    opened = client.get(address)
    data = rendered_inputs(opened.content.decode())
    assert data["first"] == str(MAX_SLIDE_NUMBER) and button(opened, action)
    if route != "cut-again":
        refusal = client.post(address, {**data, "count": "2"})
        assert NUMBERS_FULL in main_text(refusal)
        assert button(refusal, action) and source.count() == MAX_SLIDE_NUMBER - 1
        assert client.post(address, {**data, "count": "1"}).status_code == 302
    else:
        # A colleague records the last number for another slide before this replacement.
        fill_source(part, block, revision, supervisor, MAX_SLIDE_NUMBER, MAX_SLIDE_NUMBER)
    assert source.count() == MAX_SLIDE_NUMBER
    pages = [client.get(address, follow=True), client.post(address, data, follow=True)]
    for page in pages:
        assert not button(page, action) and f"-{MAX_SLIDE_NUMBER + 1}" not in main_text(page), (
            route,
            [button(p, action) for p in pages],
            [rendered_inputs(p.content.decode()).get("first") for p in pages],
        )
