"""A damaged row index must preserve the technician's quantity without choosing its source."""

import re

import pytest

from core.models import AuditEvent
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round6_batch_rows import opened

blocks = bench.blocks
pytestmark = pytest.mark.django_db


def cut_events():
    return AuditEvent.objects.filter(action="slide.cut")


def assert_recorded(actor, blocks, expected_counts):
    slides = list(Slide.objects.order_by("block__number", "number"))
    assert [(slide.block_id, slide.number) for slide in slides] == [
        (block.pk, number)
        for block, count in zip(blocks, expected_counts, strict=True)
        for number in range(1, count + 1)
    ]
    assert sorted(cut_events().values_list("object_id", "actor_id")) == sorted(
        (str(slide.pk), actor.pk) for slide in slides
    )


def visible_counts(page, code, counts):
    errors = list(page.context["form"].non_field_errors())
    for count in counts:
        assert any(
            code in message and re.search(rf"(?<![\w.]){count}(?![\w.])", message)
            for message in errors
        ), f"The {code} quantity {count} is missing from {errors}"


@pytest.mark.parametrize(
    "index",
    ["row", "00001", "7.5", "row-A", "-1", ""],
    ids=["word", "five-digits", "decimal", "hyphenated", "negative", "empty"],
)
def test_a_noncanonical_row_keeps_its_entered_count_visible_on_the_refusal(
    client, histotechnologist, case, blocks, he, index
):
    address, data = opened(client, histotechnologist, case)
    data["cut-0-count"] = "17"
    # Only the row keys are damaged. The case ID, block IDs, first numbers and counts
    # are exactly the same values as on the two synthetic blocks' original form.
    for field in ("block", "first", "count"):
        data[f"cut-{index}-{field}"] = data.pop(f"cut-0-{field}")
    refused = client.post(address, data)
    assert refused.status_code == 200
    assert_recorded(histotechnologist, blocks, (0, 0))
    texts = list(refused.context["form"].non_field_errors())
    assert any("incomplete or out of date" in message for message in texts)
    assert not any("Not on the form" in message and "A1" in message for message in texts)
    retry_fields = rendered_inputs(refused.content.decode())
    assert (retry_fields["cut-0-count"], retry_fields["cut-1-count"]) == ("0", "4")
    reply = client.post(address, retry_fields)
    assert reply.status_code == 302
    assert_recorded(histotechnologist, blocks, (0, 4))
    visible_counts(refused, "A1", ["17"])


@pytest.mark.parametrize(
    "index",
    ["00000", "two_rows", "two-rows", ""],
    ids=["five-digits", "underscore", "hyphenated", "empty"],
)
def test_contesting_a_regular_row_also_returns_the_quantity_on_the_competing_row(
    client, histotechnologist, case, blocks, he, index
):
    address, data = opened(client, histotechnologist, case)
    for field in ("block", "first", "count"):
        data[f"cut-{index}-{field}"] = "17" if field == "count" else data[f"cut-0-{field}"]
    refused = client.post(address, data)
    assert refused.status_code == 200
    assert_recorded(histotechnologist, blocks, (0, 0))
    retry_fields = rendered_inputs(refused.content.decode())
    assert (retry_fields["cut-0-count"], retry_fields["cut-1-count"]) == ("0", "4")
    assert client.post(address, retry_fields).status_code == 302
    assert_recorded(histotechnologist, blocks, (0, 4))
    visible_counts(refused, "A1", ["2", "17"])


@pytest.mark.parametrize("index", ["9.0", "two-sources", ""])
def test_both_sources_of_a_noncanonical_row_are_held_until_explicitly_assigned(
    client, histotechnologist, case, blocks, he, index
):
    address, data = opened(client, histotechnologist, case)
    data[f"cut-{index}-block"] = [data["cut-0-block"], data["cut-1-block"]]
    data[f"cut-{index}-first"] = "1"
    data[f"cut-{index}-count"] = "17"
    refused = client.post(address, data)
    assert refused.status_code == 200
    assert_recorded(histotechnologist, blocks, (0, 0))
    retry_fields = rendered_inputs(refused.content.decode())
    assert (retry_fields["cut-0-count"], retry_fields["cut-1-count"]) == ("0", "0")
    assert client.post(address, retry_fields).status_code == 200
    assert_recorded(histotechnologist, blocks, (0, 0))
    retry_fields.update({"cut-0-count": "2", "cut-1-count": "4"})
    assert client.post(address, retry_fields).status_code == 302
    assert_recorded(histotechnologist, blocks, (2, 4))
