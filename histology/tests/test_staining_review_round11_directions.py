"""Distinguish a zero request from the block's eligibility for its first slides."""

import pytest

from core.models import AuditEvent
from histology.models import Slide
from histology.services import withdraw_block
from histology.tests import test_staining_review_round7_batch_deferral as previous
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button
from histology.tests.test_staining_review_round6_batch_rows import opened
from histology.tests.test_staining_review_round8_carried import notices, rows

blocks = previous.blocks
legacy = previous.legacy
pytestmark = pytest.mark.django_db


def carried(page):
    return next(message for message in notices(page) if "Not kept" in message)


def cut_records():
    return Slide.objects.count(), AuditEvent.objects.filter(action="slide.cut").count()


def withdraw(supervisor, case, block):
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=block.pk,
        expected_revision=block.revision,
        reason="Synthetic cassette withdrawn.",
    )


def check_available(page, code):
    message = carried(page)
    assert code in message
    assert "None of the blocks they name is waiting" not in message, message
    assert "No block is left to cut them from" not in message, message


@pytest.mark.parametrize("zeroes", [["0"], ["-0", "0.00"]], ids=["one-zero", "equivalent-zeroes"])
def test_a_visible_block_left_at_zero_still_waits_for_its_first_slides(
    client, histotechnologist, case, blocks, he, zeroes
):
    address, data = opened(client, histotechnologist, case)
    data["cut-0-first"] = ["1", "1"]
    data["cut-0-count"] = zeroes
    page = client.post(address, data)
    assert page.status_code == 200 and cut_records() == (0, 0)
    assert rows(page) == {"A1": "0", "A2": "4"}
    assert client.post(address, rendered_inputs(page.content.decode())).status_code == 302
    assert cut_records() == (4, 4) and not Slide.objects.filter(block=blocks[0]).exists()
    assert rows(client.get(address)) == {"A1": "1"}
    check_available(page, "A1")


def test_a_deferred_block_left_at_zero_still_waits_for_its_first_slides(client, case, legacy):
    address, data, last = legacy
    for index in range(1, 500):
        data[f"cut-{index}-count"] = "0"
    data["cut-500-first"] = ["1", "1"]
    data["cut-500-count"] = "0"
    page = client.post(address, data)
    assert page.status_code == 200 and cut_records() == (0, 0)
    assert len(rows(page)) == 500 and "A501" not in rows(page)
    assert client.post(address, rendered_inputs(page.content.decode())).status_code == 302
    assert cut_records() == (1, 1) and not Slide.objects.filter(block=last).exists()
    assert rows(client.get(address))["A501"] == "1"
    check_available(page, "A501")


def test_a_zero_block_still_waits_when_the_only_positive_carried_block_was_withdrawn(
    client, supervisor, histotechnologist, case, blocks, he
):
    address, data = opened(client, histotechnologist, case)
    data["cut-0-first"] = data["cut-1-first"] = ["1", "1"]
    data["cut-0-count"] = "0"
    withdraw(supervisor, case, blocks[1])
    page = client.post(address, data)
    assert page.status_code == 200 and cut_records() == (0, 0)
    assert rows(page) == {"A1": "0"} and button(page, "Record slides")
    assert any("withdrawn" in message and "A2" in message for message in notices(page))
    assert "A1 (0)" in carried(page) and "A2 (4)" in carried(page)
    assert client.post(address, rendered_inputs(page.content.decode())).status_code == 200
    assert cut_records() == (0, 0)
    check_available(page, "A1")


@pytest.mark.parametrize("entry", [None, "", "-3", "2.5", ["0", "4"], "51", "3"])
def test_a_listed_row_that_needs_a_count_or_correction_gets_its_own_editable_destination(
    client, histotechnologist, case, blocks, he, entry
):
    address, data = opened(client, histotechnologist, case)
    data["cut-0-first"] = data["cut-1-first"] = ["1", "1"]
    data["cut-0-count"] = ["0.0", "-0"]
    if entry is None:
        del data["cut-1-count"]
    else:
        data["cut-1-count"] = entry
    page = client.post(address, data)
    assert page.status_code == 200 and rows(page) == {"A1": "0", "A2": "0"}
    assert cut_records() == (0, 0)
    notice = carried(page)
    assert "A1 (0.0, -0)" in notice
    assert "on A2 below" in notice and "on A1" not in notice
    assert "own Cut slides page" not in notice
    assert "None of the blocks they name is waiting" not in notice
    retry = rendered_inputs(page.content.decode())
    retry["cut-1-count"] = "3"
    assert client.post(address, retry).status_code == 302
    assert cut_records() == (3, 3) and Slide.objects.filter(block=blocks[1]).count() == 3


@pytest.mark.parametrize("listed,deferred", [("0", "3"), ("3", "0")])
def test_zero_only_work_gets_no_destination_when_positive_work_has_one(
    client, case, legacy, listed, deferred
):
    address, data, last = legacy
    for index in range(499):
        data[f"cut-{index}-count"] = "0"
    data["cut-499-first"] = data["cut-500-first"] = ["1", "1"]
    data["cut-499-count"], data["cut-500-count"] = listed, deferred
    page = client.post(address, data)
    assert page.status_code == 200 and cut_records() == (0, 0)
    assert len(rows(page)) == 500 and rows(page)["A500"] == "0" and "A501" not in rows(page)
    notice = carried(page)
    assert "A500 (" + listed + ")" in notice and "A501 (" + deferred + ")" in notice
    assert ("on A500 below" in notice) == (listed == "3")
    assert ("Cut A501 from" in notice) == (deferred == "3")
    assert "None of the blocks they name is waiting" not in notice
    assert button(client.get(url("cut", case.pk, last.pk)), "Record slides")


def test_truly_retired_zero_rows_have_no_destination_and_no_first_cut(
    client, histotechnologist, supervisor, case, blocks, he
):
    address, data = opened(client, histotechnologist, case)
    for index, block in enumerate(blocks):
        data[f"cut-{index}-first"] = ["1", "1"]
        data[f"cut-{index}-count"] = "0"
        withdraw(supervisor, case, block)
    page = client.post(address, data)
    assert page.status_code == 200 and not rows(page) and not button(page, "Record slides")
    assert "No block is left to cut them from" in carried(page)
    assert "own Cut slides page" not in carried(page)
    assert cut_records() == (0, 0)
