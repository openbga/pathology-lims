"""The count a technician can save and the next step possible at a source's limit."""

import re
from html import unescape

import pytest

from catalog.selectors import current_revision
from core.models import AuditEvent
from histology.microtomy import MAX_SLIDE_NUMBER, cut_again, waiting
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, main_text, reject
from histology.tests.test_staining_review_round4_number_limit import fill_source
from histology.tests.test_staining_review_round6_capacity_pages import page_source

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("route", ["cut", "prepare"])
@pytest.mark.parametrize("reserved", [False, True])
def test_stable_overflow_explains_how_many_can_be_saved_now(
    client, case, supervisor, parts, blocks, he, route, reserved
):
    remaining = 3
    address, source, action = page_source(
        client, case, parts, blocks, he, supervisor, route, remaining
    )
    if reserved:
        reject(supervisor, case, source.get(number=1), replace=True)
    room = remaining - int(reserved)
    data = rendered_inputs(client.get(address).content.decode())
    before = (source.count(), AuditEvent.objects.count(), current_revision(he).pk)
    refused = client.post(address, {**data, "count": "4"})
    assert refused.status_code == 200 and button(refused, action)
    assert before == (source.count(), AuditEvent.objects.count(), current_revision(he).pk)
    refreshed = rendered_inputs(refused.content.decode())
    assert refreshed["first"] == data["first"] == str(MAX_SLIDE_NUMBER - remaining + 1)
    assert refreshed["stain"] == data["stain"] and refreshed["count"] == "4"
    assert client.post(address, {**refreshed, "count": str(room)}).status_code == 302
    assert source.count() == before[0] + room

    errors = refused.context["form"]
    count_message = " ".join(errors["count"].errors)
    advice = " ".join(errors.non_field_errors())
    room_in_words = {2: "two", 3: "three"}[room]
    explains_room = bool(re.search(rf"\b(?:{room}|{room_in_words})\b", count_message, re.I))
    assert (explains_room, "changed while you were saving" in main_text(refused)) == (
        True,
        False,
    ), (count_message, advice)


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_legacy_shortage_does_not_offer_more_replacements_than_the_source_supports(
    client, case, supervisor, parts, blocks, he, route
):
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, route, 2)
    block = blocks[0] if route == "cut" else None
    first, second = [source.get(number=n) for n in (1, 2)]
    for slide in (first, second):
        reject(supervisor, case, slide, replace=True)
    # The old ordinary cutter could spend a reserved number. This is the same legal legacy
    # fixture used in the Z7 proof, one step before the last physical number is consumed.
    fill_source(
        parts[0],
        block,
        current_revision(he),
        supervisor,
        MAX_SLIDE_NUMBER - 1,
        MAX_SLIDE_NUMBER - 1,
    )
    issued = client.get(address)
    data = rendered_inputs(issued.content.decode())
    redrawn = client.post(address, {**data, "count": ""})
    for page in (issued, redrawn):
        assert page.status_code == 200 and not button(page, action)
        assert not rendered_inputs(page.content.decode())["first"]
    assert waiting(parts[0].pk, block.pk if block else None) == 2
    made = cut_again(
        actor=supervisor, case_id=case.pk, slide_id=first.pk, first=MAX_SLIDE_NUMBER, stain=he.pk
    )
    assert made.replaces_id == first.pk and source.count() == MAX_SLIDE_NUMBER
    assert waiting(parts[0].pk, block.pk if block else None) == 1
    unavailable = client.get(url("cut-again", case.pk, second.pk))
    assert not button(unavailable, "Record the slide") and "no further slide" in main_text(
        unavailable
    )

    inaccurate = {}
    for method, page in (("GET", issued), ("POST", redrawn)):
        message = " ".join(page.context["form"].non_field_errors())
        # The page may name both waiting slides, but it must not direct both replacements
        # unconditionally when only one can be recorded.
        claims_both = "cut them again" in message.lower()
        explains_shortage = bool(
            re.search(r"\bonly (?:one|1)\b|\b(?:one|1) (?:of|can)\b", message, re.I)
        )
        if claims_both and not explains_shortage:
            inaccurate[method] = message
    assert not inaccurate, inaccurate


def test_full_legacy_block_offers_no_cut_again_link_to_a_retired_step(
    client, case, supervisor, parts, blocks, he
):
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, "cut", 1)
    rejected = source.get(number=1)
    reject(supervisor, case, rejected, replace=True)
    # Simulate the former ordinary cutter consuming its final number, without disabling checks.
    fill_source(
        parts[0], blocks[0], current_revision(he), supervisor, MAX_SLIDE_NUMBER, MAX_SLIDE_NUMBER
    )
    recut_url = url("cut-again", case.pk, rejected.pk)
    unavailable = client.get(recut_url)
    assert unavailable.status_code == 200 and not button(unavailable, "Record the slide")
    assert "no further slide" in main_text(unavailable)
    issued = client.get(address)
    redrawn = client.post(address, {**rendered_inputs(issued.content.decode()), "count": "1"})
    impossible_actions = {}
    for method, page in (("GET", issued), ("POST", redrawn)):
        assert page.status_code == 200 and not button(page, action)
        assert "cannot be cut again" in main_text(page)
        links = re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page.content.decode(), re.S)
        labels = [
            " ".join(unescape(re.sub("<[^>]+>", " ", label)).split())
            for href, label in links
            if href == recut_url
        ]
        actions = [
            label
            for label in labels
            if label.lower().startswith("cut ") and label.lower().endswith(" again")
        ]
        if actions:
            impossible_actions[method] = actions
    assert not impossible_actions, impossible_actions
