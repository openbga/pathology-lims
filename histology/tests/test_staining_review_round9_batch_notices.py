"""First-cut recovery messages refer to blocks the person can identify and cut now."""

import pytest

from core.models import AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.models import Slide
from histology.services import add_blocks, withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round6_batch_rows import opened
from histology.tests.test_staining_review_round8_carried import notices, rows

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("identities", ["missing", "blank", "invalid", "one-known"])
def test_a_real_block_added_after_a_posted_row_set_is_named_on_the_returned_form(
    client, supervisor, histotechnologist, case, parts, blocks, he, identities
):
    address, data = opened(client, histotechnologist, case)
    for i in range(2):
        key = f"cut-{i}-block"
        if identities == "one-known" and i == 0:
            data["cut-0-first"] = ["1", "1"]
        elif identities in ("one-known", "missing"):
            del data[key]
        else:
            data[key] = "" if identities == "blank" else "unassigned"
    add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        first_number=3,
        blocks=["Synthetic block added between requests"],
    )
    page = client.post(address, data)
    assert page.status_code == 200 and rows(page) == {"A1": "0", "A2": "0", "A3": "0"}
    assert not Slide.objects.exists() and not AuditEvent.objects.filter(action="slide.cut").exists()
    messages = notices(page)
    assert any("incomplete or out of date" in m for m in messages)
    assert any("(2)" in m and "(4)" in m for m in messages)
    # Without either hidden identity the backend cannot know which blocks were on the original
    # GET. It can still identify the currently listed blocks the received rows did not name.
    assert any("A3" in message for message in messages), messages


@pytest.mark.parametrize("source_state", ["withdrawn", "cut", "open"])
def test_first_cut_recovery_only_directs_staff_to_a_block_that_can_still_take_first_slides(
    client, supervisor, histotechnologist, case, blocks, he, source_state
):
    address, data = opened(client, histotechnologist, case)
    block = blocks[0]
    data["cut-0-count"] = ["2", "2"]
    if source_state == "withdrawn":
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Synthetic cassette withdrawn",
        )
    if source_state == "cut":
        cut_slides(
            actor=supervisor,
            case_id=case.pk,
            cuts=[Cut(block.pk, 1, 2)],
            kind="initial",
            stain=he.pk,
        )
    before = AuditEvent.objects.filter(action="slide.cut").count()
    page = client.post(address, data)
    assert (
        page.status_code == 200 and AuditEvent.objects.filter(action="slide.cut").count() == before
    )
    assert before == (2 if source_state == "cut" else 0)
    carry = next(m for m in notices(page) if "A1 (2, 2)" in m)
    if source_state == "open":
        assert rows(page) == {"A1": "0", "A2": "4"}
        return
    assert rows(page) == {"A2": "4"}
    assert any("A1" in m and "withdrawn" in m for m in notices(page))
    slides_page = client.get(url("slides", case.pk))
    individual = url("cut", case.pk, block.pk)
    if source_state == "withdrawn":
        assert f'href="{individual}"' not in slides_page.content.decode()
        destination = client.get(individual)
        assert destination.status_code == 302 and destination.url == url("slides", case.pk)
    else:
        assert f'href="{individual}"' in slides_page.content.decode()
        destination = client.get(individual)
        next_cut = rendered_inputs(destination.content.decode())
        assert next_cut["first"] == "3"
        next_cut["count"] = "2"
        assert client.post(individual, next_cut).status_code == 302
        assert list(
            Slide.objects.filter(block=block).order_by("number").values_list("number", flat=True)
        ) == [1, 2, 3, 4]
        assert AuditEvent.objects.filter(action="slide.cut").count() == before + 2
    # A2 is still editable, but A1 is the only source named in this recovery advice. An explicit
    # exception for the unavailable source, or omitting the instruction, would both be correct.
    generic_direction = "cut them from each block's own Cut slides page" in carry
    explains_unavailable = any(
        word in carry.lower() for word in ("already cut", "withdrawn", "uncut")
    )
    assert not generic_direction or explains_unavailable, carry
