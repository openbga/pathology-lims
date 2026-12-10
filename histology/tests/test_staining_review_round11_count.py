"""The two capacity limits on a source where ordinary and replacement work both remain."""

import re

import pytest

from core.models import AuditEvent
from histology.forms import CutForm
from histology.microtomy import MAX_SLIDE_NUMBER, waiting
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, reject
from histology.tests.test_staining_review_round6_capacity_pages import page_source

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


def check_limits(page, action, typed, ordinary, reserved):
    assert page.status_code == 200 and button(page, action)
    assert rendered_inputs(page.content.decode())["count"] == typed
    errors = list(page.context["form"]["count"].errors)
    capacity = next(message for message in errors if "waiting to be cut again" in message)
    for amount in (ordinary, reserved, min(ordinary, 50)):
        assert re.search(rf"\b{amount}\b", capacity), capacity
    assert not page.context["form"].non_field_errors()
    return capacity


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_committed_reservations_track_ordinary_room_above_at_and_below_the_save_limit(
    client, case, parts, blocks, he, histotechnologist, supervisor, route, monkeypatch
):
    # The same source passes through 52, 51, 50 and 49 available ordinary numbers.
    address, source, action = page_source(client, case, parts, blocks, he, supervisor, route, 53)
    originals = list(source.order_by("number")[:3])
    reject(supervisor, case, originals[0], replace=True)
    client.force_login(histotechnologist)
    opened = client.get(address)
    entries = rendered_inputs(opened.content.decode())
    block_id = blocks[0].pk if route == "cut" else None
    assert waiting(parts[0].pk, block_id) == 1
    start = source.count()
    events = AuditEvent.objects.filter(action="slide.cut").count()

    equal = client.post(address, {**entries, "count": "52"})
    assert equal.status_code == 200 and button(equal, action)
    count_errors = equal.context["form"]["count"].errors
    assert any("50" in message for message in count_errors)
    assert not any("waiting to be cut again" in message for message in count_errors)
    exceeded = client.post(address, {**entries, "count": "53.0"})
    above = check_limits(exceeded, action, "53.0", 52, 1)
    assert (
        source.count() == start and AuditEvent.objects.filter(action="slide.cut").count() == events
    )

    # The count only exceeds the per-save limit at validation. A colleague reserves
    # another number before the redraw, so the count then exceeds the ordinary room too.
    real_validation = CutForm.is_valid
    committed = []

    def reserve_during_validation(form):
        valid = real_validation(form)
        if not committed:
            commit_elsewhere(lambda: reject(supervisor, case, originals[1], replace=True))
            committed.append(True)
        return valid

    with monkeypatch.context() as patch:
        patch.setattr(CutForm, "is_valid", reserve_during_validation)
        crossed = client.post(address, {**entries, "count": "52"})
    assert committed and waiting(parts[0].pk, block_id) == 2
    newer = check_limits(crossed, action, "52", 51, 2)
    assert newer != above and not re.search(r"\b52\b", newer)

    reject(supervisor, case, originals[2], replace=True)
    at_limit = client.post(address, {**entries, "count": "51"})
    check_limits(at_limit, action, "51", 50, 3)
    assert (
        source.count() == start and AuditEvent.objects.filter(action="slide.cut").count() == events
    )
    assert client.post(address, {**entries, "count": "1"}).status_code == 302

    fresh = rendered_inputs(client.get(address).content.decode())
    assert int(fresh["first"]) == int(entries["first"]) + 1
    too_many = client.post(address, {**fresh, "count": "50"})
    check_limits(too_many, action, "50", 49, 3)
    assert source.count() == start + 1
    assert client.post(address, {**fresh, "count": "49"}).status_code == 302
    assert source.count() == start + 50
    assert AuditEvent.objects.filter(action="slide.cut").count() == events + 50
    assert waiting(parts[0].pk, block_id) == 3 and not button(client.get(address), action)
    for index, original in enumerate(originals):
        recut = url("cut-again", case.pk, original.pk)
        current = client.get(recut)
        assert button(current, "Record the slide")
        assert client.post(recut, rendered_inputs(current.content.decode())).status_code == 302
        assert source.get(replaces=original).number == MAX_SLIDE_NUMBER - 2 + index
    assert source.count() == MAX_SLIDE_NUMBER and waiting(parts[0].pk, block_id) == 0
