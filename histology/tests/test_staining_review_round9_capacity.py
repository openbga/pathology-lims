"""Limits on a single save, and the replacements a technician can record on the live case."""

import re

import pytest

from catalog.models import Stain
from core.models import AuditEvent
from histology import microtomy_views
from histology.microtomy import MAX_SLIDE_NUMBER, Cut, cut_slides, waiting
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, cut, main_text, reject
from histology.tests.test_staining_review_round6_capacity_pages import page_source
from histology.tests.test_staining_review_round6_catalog import restore
from histology.tests.test_staining_review_round8_capacity import action_links

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("route", ["cut", "prepare"])
@pytest.mark.parametrize("reserved", [False, True])
def test_current_room_above_fifty_is_not_given_as_the_maximum_for_one_save(
    client, case, supervisor, parts, blocks, he, route, reserved
):
    room = 51
    address, source, action = page_source(
        client, case, parts, blocks, he, supervisor, route, room + int(reserved)
    )
    if reserved:
        reject(supervisor, case, source.get(number=1), replace=True)
    opened = client.get(address)
    issued = rendered_inputs(opened.content.decode())
    before = (source.count(), AuditEvent.objects.count())
    too_many = client.post(address, {**issued, "count": "52"})
    assert too_many.status_code == 200 and button(too_many, action)
    assert rendered_inputs(too_many.content.decode())["count"] == "52"
    # Fifty-one numbers really are free for ordinary slides, but not in one save.
    rejected = client.post(address, {**issued, "count": str(room)})
    assert rejected.status_code == 200
    assert before == (source.count(), AuditEvent.objects.count())
    assert client.post(address, {**issued, "count": "50"}).status_code == 302
    last = rendered_inputs(client.get(address).content.decode())
    assert client.post(address, {**last, "count": "1"}).status_code == 302
    assert source.count() == before[0] + room
    assert waiting(parts[0].pk, blocks[0].pk if route == "cut" else None) == int(reserved)
    message = " ".join(too_many.context["form"]["count"].errors)
    # It is accurate to give the total room of 51, alongside the one-save limit of 50.
    # The instruction about how many to cut here may never request a correction that fails.
    assert not re.search(r"\bcut at most 51(?: here)?\.$", message, re.I), message


@pytest.mark.parametrize("mixed", [False, True])
def test_reserved_only_block_does_not_direct_a_stained_recut_while_its_only_stain_is_retired(
    client, case, supervisor, parts, blocks, pas, mixed
):
    address, source, action = page_source(
        client, case, parts, blocks, pas, supervisor, "cut", 3 if mixed else 1
    )
    original = source.get(number=1)
    reject(supervisor, case, original, replace=True)
    recut = url("cut-again", case.pk, original.pk)
    unstained_url = None
    if mixed:
        unstained = cut_slides(
            actor=supervisor,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, MAX_SLIDE_NUMBER - 2, 1)],
            kind="unstained",
        )[0]
        reject(supervisor, case, unstained, replace=True)
        unstained_url = url("cut-again", case.pk, unstained.pk)
    active = client.get(address)
    assert recut in action_links(active) and not button(active, action)
    before = source.count()
    retire(supervisor, pas)
    assert not Stain.objects.filter(is_active=True).exists()
    pages = {
        "GET": client.get(address),
        "POST": client.post(address, {**rendered_inputs(active.content.decode()), "count": "1"}),
    }
    for page in pages.values():
        assert page.status_code == 200 and not button(page, action)
        assert set(action_links(page)) == ({unstained_url} if mixed else set())
        assert "the stain catalog offers no stain" in main_text(page)
    unavailable = client.get(recut)
    assert not button(unavailable, "Record the slide") and "offers no stain" in main_text(
        unavailable
    )
    assert client.post(recut, rendered_inputs(unavailable.content.decode())).status_code == 200
    assert source.count() == before and not source.filter(replaces=original).exists()

    if mixed:
        possible = client.get(unstained_url)
        assert button(possible, "Record the slide")
        assert (
            client.post(unstained_url, rendered_inputs(possible.content.decode())).status_code
            == 302
        )
        assert source.get(replaces=unstained).number == MAX_SLIDE_NUMBER - 1
    restore(supervisor, pas)
    restored = client.get(address)
    assert recut in action_links(restored)
    available = client.get(recut)
    assert button(available, "Record the slide")
    assert client.post(recut, rendered_inputs(available.content.decode())).status_code == 302
    assert source.get(replaces=original).number == MAX_SLIDE_NUMBER
    assert waiting(parts[0].pk, blocks[0].pk) == 0

    instructions = {
        method: " ".join(page.context["form"].non_field_errors()) for method, page in pages.items()
    }
    assert not any(
        re.search(r"cut (?:it|them) again from Staining and checking", msg)
        and "stain" not in msg.lower().replace("staining and checking", "")
        for msg in instructions.values()
    ), instructions


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_block_recut_links_and_stain_options_follow_the_same_reading_during_a_catalog_change(
    client, monkeypatch, case, supervisor, histotechnologist, blocks, pas, method
):
    block = blocks[0]
    stained = cut(histotechnologist, case, block, 1, pas)
    unstained = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(block.pk, 2, 1)],
        kind="unstained",
    )[0]
    for item in (stained, unstained):
        reject(supervisor, case, item, replace=True)
    client.force_login(histotechnologist)
    address = url("cut", case.pk, block.pk)
    stained_url = url("cut-again", case.pk, stained.pk)
    unstained_url = url("cut-again", case.pk, unstained.pk)
    issued = rendered_inputs(client.get(address).content.decode())
    if method == "POST":
        retire(supervisor, pas)
    original = microtomy_views.stain_choices
    calls = []

    def change_after_link_decision():
        choices = original()
        calls.append(bool(choices))
        if len(calls) == (1 if method == "GET" else 2):
            operation = retire if method == "GET" else restore
            commit_elsewhere(lambda: operation(supervisor, pas))
        return choices

    with monkeypatch.context() as patch:
        patch.setattr(microtomy_views, "stain_choices", change_after_link_decision)
        page = (
            client.get(address)
            if method == "GET"
            else client.post(address, {**issued, "count": ""})
        )
    assert calls == ([True] if method == "GET" else [False, False])
    for response, catalog_open in (
        (page, method == "GET"),
        (client.get(address), method == "POST"),
    ):
        assert response.status_code == 200
        values = {value for value, _ in response.context["form"].fields["stain"].choices}
        assert (f"{pas.pk}.1" in values) == catalog_open
        expected = {unstained_url, stained_url} if catalog_open else {unstained_url}
        assert set(action_links(response)) == expected
    assert button(client.get(stained_url), "Record the slide") == (method == "POST")
    ordinary = client.get(unstained_url)
    assert button(ordinary, "Record the slide")
    assert client.post(unstained_url, rendered_inputs(ordinary.content.decode())).status_code == 302
    assert Slide.objects.get(replaces=unstained).kind == "unstained"


def test_good_to_know_does_not_promise_recut_links_when_every_replacement_is_unavailable(
    client, case, supervisor, histotechnologist, blocks, pas
):
    block = blocks[0]
    stained = cut(histotechnologist, case, block, 1, pas)
    reject(supervisor, case, stained, replace=True)
    client.force_login(histotechnologist)
    address = url("cut", case.pk, block.pk)
    recut = url("cut-again", case.pk, stained.pk)
    assert recut in action_links(client.get(address))
    retire(supervisor, pas)
    page = client.get(address)
    assert button(page, "Record slides")  # The block has ample room for unstained cuts.
    assert not action_links(page) and "the stain catalog offers no stain" in main_text(page)
    assert not button(client.get(recut), "Record the slide")
    doc = page.context["page_documentation"]
    action = next(
        item["description"]
        for section in doc["sections"]
        for item in section["items"]
        if item["label"] == "To cut again"
    )
    assert "number left" in action and "catalog offers a stain" in action
    tips = [tip for tip in doc["good_to_know"] if "waiting to be cut again" in tip]
    assert all(tip in page.content.decode() for tip in tips)
    # A general explanation of the links is accurate if it states when they are offered.
    incorrect = [
        tip
        for tip in tips
        if "with links." in tip and not re.search(r"\b(?:if|when|while|unless|except)\b", tip, re.I)
    ]
    assert not incorrect, incorrect
