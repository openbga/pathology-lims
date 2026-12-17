"""Source room, one-save limits and the replacement links described in the delivered Help."""

import re
from html import unescape

import pytest

from core.models import AuditEvent
from histology.microtomy import MAX_SLIDE_NUMBER, Cut, cut_slides, waiting
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, cut, main_text, reject
from histology.tests.test_staining_review_round6_capacity_pages import page_source
from histology.tests.test_staining_review_round6_catalog import restore
from histology.tests.test_staining_review_round8_capacity import action_links

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("route", ["cut", "prepare"])
@pytest.mark.parametrize("kept", [0, 2])
def test_count_refusal_distinguishes_source_room_from_the_amount_that_can_be_saved_once(
    client, case, supervisor, parts, blocks, he, route, kept
):
    ordinary_room = 51
    address, source, action = page_source(
        client, case, parts, blocks, he, supervisor, route, ordinary_room + kept
    )
    rejected = list(source.order_by("number")[:kept])
    for original in rejected:
        reject(supervisor, case, original, replace=True)
    block_pk = blocks[0].pk if route == "cut" else None
    assert waiting(parts[0].pk, block_pk) == kept
    assert MAX_SLIDE_NUMBER - source.count() == ordinary_room + kept

    inputs = rendered_inputs(client.get(address).content.decode())
    before = (source.count(), AuditEvent.objects.count())
    refused = client.post(address, {**inputs, "count": "52"})
    assert refused.status_code == 200 and button(refused, action)
    assert rendered_inputs(refused.content.decode())["count"] == "52"
    assert before == (source.count(), AuditEvent.objects.count())
    count_message = " ".join(refused.context["form"]["count"].errors)
    assert "50" in count_message and not re.search(r"cut at most 51\b", count_message, re.I)
    # A correction at the per-save boundary succeeds, then the remaining ordinary slot
    # may be used without taking either number kept for a replacement.
    assert client.post(address, {**inputs, "count": "50"}).status_code == 302
    last = rendered_inputs(client.get(address).content.decode())
    over_one = client.post(address, {**last, "count": "2"})
    assert over_one.status_code == 200 and source.count() == before[0] + 50
    assert re.search(r"\b1\b", " ".join(over_one.context["form"]["count"].errors))
    assert client.post(address, {**last, "count": "1"}).status_code == 302
    assert source.count() == before[0] + ordinary_room and waiting(parts[0].pk, block_pk) == kept
    for original in rejected:
        recut = url("cut-again", case.pk, original.pk)
        available = client.get(recut)
        assert button(available, "Record the slide")
        assert client.post(recut, rendered_inputs(available.content.decode())).status_code == 302
    assert source.count() == MAX_SLIDE_NUMBER and waiting(parts[0].pk, block_pk) == 0

    # Either the ordinary allowance or the total free slots and reserved portion makes
    # the actual source capacity visible alongside the limit for this one submission.
    capacities = (ordinary_room, ordinary_room + kept)
    assert any(re.search(rf"\b{number}\b", count_message) for number in capacities), (
        f"{ordinary_room} ordinary slides fit, {kept} slots were reserved, "
        f"and one save can take 50. The count guidance was: {count_message}"
    )


def test_delivered_help_and_warning_follow_each_pending_slide_through_catalog_changes(
    client, case, supervisor, histotechnologist, blocks, pas
):
    block = blocks[0]
    stained = cut(histotechnologist, case, block, 1, pas)
    unstained = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(block.pk, 2, 1)],
        kind="unstained",
    )[0]
    for original in (stained, unstained):
        reject(supervisor, case, original, replace=True)
    client.force_login(histotechnologist)
    address = url("cut", case.pk, block.pk)
    stained_url = url("cut-again", case.pk, stained.pk)
    unstained_url = url("cut-again", case.pk, unstained.pk)

    def check_drawer(pending, possible):
        opened = client.get(address)
        invalid = client.post(address, {**rendered_inputs(opened.content.decode()), "count": ""})
        for page in (opened, invalid):
            assert page.status_code == 200 and button(page, "Record slides")
            tip = next(
                text
                for text in page.context["page_documentation"]["good_to_know"]
                if "waiting to be cut again" in text
            )
            assert tip in unescape(page.content.decode())
            assert re.search(r"\b(if|when|while|unless|can be cut again now)\b", tip)
            assert set(action_links(page)) == possible
            for original, label in ((stained_url, "A1-1"), (unstained_url, "A1-2")):
                if original in pending:
                    assert label in main_text(page)
                    assert button(client.get(original), "Record the slide") == (
                        original in possible
                    )

    check_drawer({stained_url, unstained_url}, {stained_url, unstained_url})
    retire(supervisor, pas)
    check_drawer({stained_url, unstained_url}, {unstained_url})
    replacement = client.get(unstained_url)
    assert (
        client.post(unstained_url, rendered_inputs(replacement.content.decode())).status_code == 302
    )
    check_drawer({stained_url}, set())
    restore(supervisor, pas)
    check_drawer({stained_url}, {stained_url})
    replacement = client.get(stained_url)
    assert (
        client.post(stained_url, rendered_inputs(replacement.content.decode())).status_code == 302
    )
    assert Slide.objects.filter(replaces__in=[stained, unstained]).count() == 2
    assert not action_links(client.get(address))
