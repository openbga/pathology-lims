"""The number and action left after a refusal and another technician's save."""

import pytest

from histology import microtomy_views
from histology.microtomy import MAX_SLIDE_NUMBER, cut_again, waiting
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import (
    after_refusal,
    button,
    main_text,
    reject,
)
from histology.tests.test_staining_review_round6_capacity_pages import page_source

blocks = bench.blocks
slide = bench.slide
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_filling_a_reservation_between_refusal_and_redraw_advances_the_number_and_keeps_room(
    client, monkeypatch, case, supervisor, parts, blocks, he, route
):
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, route, 4)
    original = source.get(number=1)
    reject(supervisor, case, original, replace=True)
    data = rendered_inputs(client.get(address).content.decode())
    service = "cut_slides" if route == "cut" else "prepare_from_part"
    with monkeypatch.context() as patch:
        after_refusal(
            patch,
            microtomy_views,
            service,
            lambda: cut_again(
                actor=supervisor,
                case_id=case.pk,
                slide_id=original.pk,
                first=int(data["first"]),
                stain=he.pk,
            ),
        )
        page = client.post(address, {**data, "count": "4"})
    assert page.status_code == 200 and button(page, action)
    assert source.get(replaces=original).number == int(data["first"])
    assert waiting(parts[0].pk, blocks[0].pk if route == "cut" else None) == 0
    current = rendered_inputs(page.content.decode())
    assert current["first"] == str(int(data["first"]) + 1)
    assert current["count"] == "4" and page.context["form"]["count"].errors
    assert "kept for slides waiting" not in main_text(page)
    assert client.post(address, {**current, "count": "3"}).status_code == 302
    assert source.count() == MAX_SLIDE_NUMBER


def test_retired_reject_preserves_a_local_invalid_entry_and_the_completed_decision(
    client, case, supervisor, histotechnologist, slide
):
    client.force_login(histotechnologist)
    address = url("reject", case.pk, slide.pk)
    issued = rendered_inputs(client.get(address).content.decode())
    reject(supervisor, case, slide, replace=False)
    page = client.post(address, {**issued, "reason": "", "to_cut_again": "yes"})
    assert page.status_code == 200 and not button(page, "Reject slide")
    assert page.context["form"]["reason"].errors
    assert page.context["form"]["to_cut_again"].value() == "yes"
    assert "was rejected by" in main_text(page)
    assert "reject it without cutting it again" not in main_text(page).lower()
    slide.refresh_from_db()
    assert slide.rejected_by == supervisor and not slide.to_cut_again
    assert rendered_inputs(page.content.decode())["expected_revision"] == str(slide.revision)
