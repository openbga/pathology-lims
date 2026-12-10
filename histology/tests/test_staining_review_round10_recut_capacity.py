"""How many replacements this source can record under the numbers and catalog in its reading."""

import re

import pytest

from catalog.selectors import current_revision
from core.models import AuditEvent
from histology import microtomy_views
from histology.microtomy import MAX_SLIDE_NUMBER, Cut, cut_slides, waiting
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, main_text, reject
from histology.tests.test_staining_review_round4_number_limit import fill_source
from histology.tests.test_staining_review_round6_capacity_controls import ordinary
from histology.tests.test_staining_review_round6_capacity_pages import page_source
from histology.tests.test_staining_review_round6_catalog import restore

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


def reservation_message(page):
    return " ".join(page.context["form"].non_field_errors())


@pytest.mark.parametrize(
    ("route", "one_unstained"),
    [("cut", False), ("prepare", False), ("cut", True)],
    ids=["stained-block", "preparations", "mixed-block"],
)
def test_overbooked_source_explains_current_replacements_as_well_as_physical_places(
    client, case, supervisor, parts, blocks, pas, route, one_unstained
):
    part = parts[0]
    block = blocks[0] if route == "cut" else None
    # Three legal reservations, on consecutive numbers with all database checks active.
    address, source, ordinary_button = page_source(
        client, case, parts, blocks, pas, supervisor, route, 3 + int(one_unstained)
    )
    stained = list(source.order_by("number")[: 3 - int(one_unstained)])
    unstained = None
    if one_unstained:
        unstained = cut_slides(
            actor=supervisor,
            case_id=case.pk,
            cuts=[Cut(block.pk, MAX_SLIDE_NUMBER - 3, 1)],
            kind="unstained",
        )[0]
    pending = [*stained, unstained] if unstained else stained
    for item in pending:
        reject(supervisor, case, item, replace=True)
    assert waiting(part.pk, block.pk if block else None) == 3
    # Historical ordinary cutting could spend a reserved number. Reconstruct that legal row
    # so there are two numbers for the three pending replacements, as in the earlier Z7 proof.
    fill_source(
        part, block, current_revision(pas), supervisor, MAX_SLIDE_NUMBER - 2, MAX_SLIDE_NUMBER - 2
    )
    assert source.count() == MAX_SLIDE_NUMBER - 2
    warm = client.get(address)
    assert warm.status_code == 200 and not button(warm, ordinary_button)
    targets = {item.pk: url("cut-again", case.pk, item.pk) for item in pending}
    first = client.get(targets[stained[0].pk])
    assert button(first, "Record the slide")
    previously_issued = rendered_inputs(first.content.decode())
    retire(supervisor, pas)
    get = client.get(address)
    post = client.post(address, {**rendered_inputs(warm.content.decode()), "count": "1"})
    for page in (get, post):
        assert page.status_code == 200 and not button(page, ordinary_button)
        assert not rendered_inputs(page.content.decode())["first"]
    before = AuditEvent.objects.filter(action="slide.cut_again").count()
    for item in stained:
        destination = client.get(targets[item.pk])
        assert not button(destination, "Record the slide") and "offers no stain" in main_text(
            destination
        )
    attempt = client.post(targets[stained[0].pk], previously_issued)
    assert attempt.status_code == 200 and not source.filter(replaces__in=stained).exists()
    assert AuditEvent.objects.filter(action="slide.cut_again").count() == before
    if unstained:
        available = client.get(targets[unstained.pk])
        assert button(available, "Record the slide")
        assert (
            client.post(
                targets[unstained.pk], rendered_inputs(available.content.decode())
            ).status_code
            == 302
        )
        assert source.get(replaces=unstained).number == MAX_SLIDE_NUMBER - 1

    restore(supervisor, pas)
    # The remaining physical places can now be used. One legacy reservation cannot be fulfilled.
    for item in stained[:-1]:
        available = client.get(targets[item.pk])
        assert button(available, "Record the slide")
        assert (
            client.post(targets[item.pk], rendered_inputs(available.content.decode())).status_code
            == 302
        )
    assert source.count() == MAX_SLIDE_NUMBER
    assert AuditEvent.objects.filter(action="slide.cut_again").count() == before + 2
    assert waiting(part.pk, block.pk if block else None) == 1
    exhausted = client.get(targets[stained[-1].pk])
    assert not button(exhausted, "Record the slide") and "no further slide" in main_text(exhausted)

    # Both pages may still give the physical ceiling of two. Their aggregate reservation
    # message must also convey what can be recorded now, which changed when the sole stain retired.
    messages = [reservation_message(page) for page in (get, post)]
    active_message = reservation_message(warm)
    actual_count = r"\b(?:one|1)\b" if one_unstained else r"\b(?:zero|0|none|no replacements?)\b"
    assert all(msg != active_message and re.search(actual_count, msg, re.I) for msg in messages), {
        "active": active_message,
        "empty GET": messages[0],
        "empty POST": messages[1],
    }


@pytest.mark.parametrize("route", ["cut", "prepare"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_exact_reservation_uses_only_this_sources_waiting_slides_and_its_catalog_reading(
    client, monkeypatch, case, supervisor, parts, blocks, pas, route, method
):
    part = parts[0]
    block = blocks[0] if route == "cut" else None
    address, source, action = page_source(client, case, parts, blocks, pas, supervisor, route, 1)
    target = source.get(number=1)
    reject(supervisor, case, target, replace=True)
    reject(supervisor, case, source.get(number=2), replace=False)
    # The other source on this part, a sibling block and another part each have a pending
    # stained replacement. None participates in the count for our one remaining place.
    other = None if block else blocks[0]
    for other_block, other_part in ((other, part), (blocks[1], part), (None, parts[1])):
        sibling = ordinary(supervisor, case, other_block, other_part, 1, pas)[0]
        reject(supervisor, case, sibling, replace=True)
    warm = client.get(address)
    assert not button(warm, action)
    if method == "POST":
        retire(supervisor, pas)
    get_count = microtomy_views._needing_stain
    inspected = []

    def change_after_read(slides, stain_offered, **source_ids):
        # Actual independent commit after the view obtained the catalog and case facts but
        # before the aggregate instruction is produced.
        operation = retire if method == "GET" else restore
        commit_elsewhere(lambda: operation(supervisor, pas))
        result = get_count(slides, stain_offered, **source_ids)
        inspected.append((stain_offered, result))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(microtomy_views, "_needing_stain", change_after_read)
        page = (
            client.get(address)
            if method == "GET"
            else client.post(address, {**rendered_inputs(warm.content.decode()), "count": "1"})
        )
    assert inspected == ([(True, 0)] if method == "GET" else [(False, 1)])
    next_page = client.get(address)
    for reading, is_open in ((page, method == "GET"), (next_page, method == "POST")):
        assert reading.status_code == 200 and not button(reading, action)
        message = reservation_message(reading)
        assert "1 rejected slide waiting" in message
        assert ("none can be cut again now" in message) == (not is_open)
        assert ("cut it again from" in message) == is_open
    recut = url("cut-again", case.pk, target.pk)
    assert button(client.get(recut), "Record the slide") == (method == "POST")
    if method == "GET":
        restore(supervisor, pas)
    available = client.get(recut)
    assert button(available, "Record the slide")
    assert client.post(recut, rendered_inputs(available.content.decode())).status_code == 302
    assert source.get(replaces=target).number == MAX_SLIDE_NUMBER
    assert waiting(part.pk, block.pk if block else None) == 0
