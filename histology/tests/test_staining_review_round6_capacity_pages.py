"""Round five's reservation, redraw and retired-number contracts at the real limit."""

import pytest

from catalog.selectors import current_revision
from histology import microtomy_views, staining_views
from histology.microtomy import MAX_SLIDE_NUMBER, cut_again, waiting
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import (
    after_refusal,
    button,
    main_text,
    reject,
)
from histology.tests.test_staining_review_round4_number_limit import fill_source

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


def page_source(client, case, parts, blocks, he, supervisor, route, left):
    part = parts[0]
    block = blocks[0] if route == "cut" else None
    fill_source(part, block, current_revision(he), supervisor, 1, MAX_SLIDE_NUMBER - left)
    source = Slide.objects.filter(part=part, block=block)
    target = block or part
    client.force_login(supervisor)
    return (
        url(route, case.pk, target.pk),
        source,
        "Record slides" if block else "Record preparations",
    )


@pytest.mark.parametrize("route", ["cut", "prepare"])
@pytest.mark.parametrize("reserved", [True, False])
def test_retired_get_and_posts_carry_no_ordinary_cut_number(
    client,
    case,
    supervisor,
    parts,
    blocks,
    he,
    route,
    reserved,
):
    address, source, action = page_source(
        client, case, parts, blocks, he, supervisor, route, int(reserved)
    )
    if reserved:
        reject(supervisor, case, source.get(number=1), replace=True)
    opened = client.get(address)
    assert opened.status_code == 200 and not button(opened, action)
    data = rendered_inputs(opened.content.decode())
    # Compare the fresh retired GET with both kinds of retired POST on the same records.
    for count in ("1", ""):
        retired = client.post(address, {**data, "count": count})
        assert retired.status_code == 200 and not button(retired, action)
        assert not rendered_inputs(retired.content.decode()).get("first")
    assert not data.get("first"), ("retired GET still issues a number", data.get("first"))


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_count_refusal_uses_the_number_of_reservations_on_the_redraw(
    client,
    monkeypatch,
    case,
    supervisor,
    parts,
    blocks,
    he,
    route,
):
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, route, 4)
    reject(supervisor, case, source.get(number=1), replace=True)
    data = rendered_inputs(client.get(address).content.decode())
    data["count"] = "4"
    service = "cut_slides" if route == "cut" else "prepare_from_part"
    with monkeypatch.context() as patch:
        after_refusal(
            patch,
            microtomy_views,
            service,
            lambda: reject(supervisor, case, source.get(number=2), replace=True),
        )
        redraw = client.post(address, data)
    assert redraw.status_code == 200 and button(redraw, action)
    assert waiting(parts[0].pk, blocks[0].pk if route == "cut" else None) == 2
    actual = rendered_inputs(redraw.content.decode())
    # Establish the numbers the database accepts now before inspecting the earlier advice.
    assert client.post(address, {**actual, "count": "3"}).status_code == 200
    assert client.post(address, {**actual, "count": "2"}).status_code == 302
    assert "cut at most 3 here" not in main_text(redraw), redraw.context["form"]["count"].errors


def test_retired_reject_does_not_tell_the_technician_to_reject_an_already_rejected_slide(
    client,
    monkeypatch,
    case,
    supervisor,
    parts,
    blocks,
    he,
):
    _, source, _ = page_source(client, case, parts, blocks, he, supervisor, "cut", 0)
    slide = source.get(number=1)
    address = url("reject", case.pk, slide.pk)
    data = rendered_inputs(client.get(address).content.decode())
    data.update(reason="Example fold.", to_cut_again="yes")
    after_refusal(
        monkeypatch,
        staining_views,
        "reject_slide",
        lambda: reject(supervisor, case, slide, replace=False),
    )
    page = client.post(address, data)
    assert page.status_code == 200 and not button(page, "Reject slide")
    assert page.context["target"].rejected and "was rejected by" in main_text(page)
    assert "reject it without cutting it again" not in main_text(page).lower(), page.context[
        "form"
    ]["to_cut_again"].errors


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_exhausted_source_does_not_direct_legacy_pending_replacements_to_an_impossible_step(
    client,
    case,
    supervisor,
    parts,
    blocks,
    he,
    route,
):
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, route, 2)
    first, second = [source.get(number=i) for i in (1, 2)]
    for slide in (first, second):
        reject(supervisor, case, slide, replace=True)
    # A legal pre-upgrade state: the old ordinary cutting service could take a reserved number.
    # Insert its sequential fixture row with the normal PostgreSQL constraints enabled.
    block = blocks[0] if route == "cut" else None
    fill_source(
        parts[0],
        block,
        current_revision(he),
        supervisor,
        MAX_SLIDE_NUMBER - 1,
        MAX_SLIDE_NUMBER - 1,
    )
    replacement = cut_again(
        actor=supervisor, case_id=case.pk, slide_id=first.pk, first=MAX_SLIDE_NUMBER, stain=he.pk
    )
    assert replacement.number == MAX_SLIDE_NUMBER
    assert waiting(parts[0].pk, block.pk if block else None) == 1
    recut = client.get(url("cut-again", case.pk, second.pk))
    assert not button(recut, "Record the slide") and "no further slide" in main_text(recut)
    form = client.get(address)
    assert form.status_code == 200 and not button(form, action)
    assert "cut it again from Staining and checking" not in main_text(form), main_text(form)
