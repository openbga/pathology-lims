"""Compare a legacy block's total places, individually eligible recuts, and stain refusals."""

import re

import pytest

from catalog.selectors import current_revision
from core.models import AuditEvent
from histology.microtomy import MAX_SLIDE_NUMBER, Cut, cut_slides, waiting
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, main_text, reject
from histology.tests.test_staining_review_round4_number_limit import fill_source
from histology.tests.test_staining_review_round6_capacity_pages import page_source
from histology.tests.test_staining_review_round6_catalog import restore
from histology.tests.test_staining_review_round8_capacity import action_links
from histology.tests.test_staining_review_round10_recut_capacity import reservation_message

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    ("places", "pick"),
    [(1, 0), (1, 1), (2, 0)],
    ids=["one-place-choose-first", "one-place-choose-second", "two-places-for-both"],
)
def test_overbooked_block_distinguishes_a_missing_stain_from_a_shared_last_number(
    client, case, supervisor, parts, blocks, pas, places, pick
):
    limit = MAX_SLIDE_NUMBER
    block = blocks[0]
    address, source, ordinary_action = page_source(
        client, case, parts, blocks, pas, supervisor, "cut", 5
    )
    issued = client.get(address)
    assert button(issued, ordinary_action)
    ordinary_entries = {
        **rendered_inputs(issued.content.decode()),
        "kind": "unstained",
        "count": "1",
    }
    stained = source.get(number=1)
    unstained = cut_slides(
        actor=supervisor, case_id=case.pk, cuts=[Cut(block.pk, limit - 4, 2)], kind="unstained"
    )
    for original in [stained, *unstained]:
        reject(supervisor, case, original, replace=True)
    # The earlier cutter could spend reserved numbers. Insert its consecutive ordinary rows
    # with constraints enabled, leaving exactly one or two numbers for these three reservations.
    fill_source(parts[0], block, current_revision(pas), supervisor, limit - 2, limit - places)
    assert source.count() == limit - places and waiting(parts[0].pk, block.pk) == 3

    stained_url = url("cut-again", case.pk, stained.pk)
    unstained_urls = [url("cut-again", case.pk, item.pk) for item in unstained]
    warm = client.get(address)
    assert not button(warm, ordinary_action)
    assert set(action_links(warm)) == {stained_url, *unstained_urls}
    stained_entry = rendered_inputs(client.get(stained_url).content.decode())
    retire(supervisor, pas)
    get = client.get(address)
    post = client.post(address, ordinary_entries)
    for page in (get, post):
        assert page.status_code == 200 and not button(page, ordinary_action)
        assert set(action_links(page)) == set(unstained_urls)
    # Only the stained replacement needs the catalog. Both unstained targets issue the same
    # next number; either can use it. Two independent test cases choose opposite slides first.
    denied = client.post(stained_url, stained_entry)
    assert denied.status_code == 200 and not button(denied, "Record the slide")
    assert "offers no stain" in main_text(denied)
    for target in unstained_urls:
        selectable = client.get(target)
        inputs = rendered_inputs(selectable.content.decode())
        assert button(selectable, "Record the slide") and "stain" not in inputs
        assert inputs["first"] == str(limit - places + 1)
    before = AuditEvent.objects.filter(action="slide.cut_again").count()
    order = [pick, 1 - pick] if places == 2 else [pick]
    for index in order:
        destination = client.get(unstained_urls[index])
        assert (
            client.post(
                unstained_urls[index], rendered_inputs(destination.content.decode())
            ).status_code
            == 302
        )
        made = source.get(replaces=unstained[index])
        assert made.kind == "unstained" and made.stain_revision_id is None
    assert source.count() == limit and waiting(parts[0].pk, block.pk) == 3 - places
    assert AuditEvent.objects.filter(action="slide.cut_again").count() == before + places
    restore(supervisor, pas)
    remaining = [stained_url] if places == 2 else [stained_url, unstained_urls[1 - pick]]
    for target in remaining:
        full = client.get(target)
        assert not button(full, "Record the slide") and "no further slide" in main_text(full)
    # Describing all remaining requests as lacking a stain is truthful when two physical
    # places take both unstained slides. With only one place, another unstained slide remains.
    failures = {}
    for method, page in (("GET", get), ("POST", post)):
        message = reservation_message(page)
        quantity = r"(?:1|one)" if places == 1 else r"(?:2|two|both)"
        immediate = (
            rf"\b{quantity}\s+(?:replacements?\s+|of them\s+)?can be "
            r"(?:cut again|recorded) (?:now|immediately)\b"
        )
        assert re.search(immediate, message, re.I), (method, message)
        assert "stain" in message.lower(), (method, message)
        if places < len(unstained) and re.search(r"no stain for the others[.]?$", message, re.I):
            failures[method] = message
    assert not failures, failures
