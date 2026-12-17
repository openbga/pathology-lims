"""Check which first-cut work the updated recovery notices ask the technician to do."""

import re
from urllib.parse import urlencode

import pytest

from core.models import AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.models import Slide
from histology.services import add_blocks, withdraw_block
from histology.tests import test_staining_review_round7_batch_deferral as previous
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round6_batch_rows import opened
from histology.tests.test_staining_review_round8_carried import notices, rows
from histology.tests.test_staining_review_round8_row_priority import visible_counts

blocks = previous.blocks
legacy = previous.legacy
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("identities", ["known", "one-missing", "all-missing", "no-rows"])
def test_new_block_notice_names_only_visible_blocks_absent_from_the_submitted_rows(
    client, supervisor, histotechnologist, case, parts, blocks, he, identities
):
    address, data = opened(client, histotechnologist, case)
    for index in range(2):
        if identities == "no-rows":
            for field in ("block", "count", "first"):
                del data[f"cut-{index}-{field}"]
        else:
            # Force a redraw while preserving the original entries and the identities under test.
            data[f"cut-{index}-first"] = ["1", "1"]
            if identities == "all-missing" or (identities == "one-missing" and index == 1):
                del data[f"cut-{index}-block"]
    if identities == "no-rows":
        data["cut-INITIAL_FORMS"] = data["cut-TOTAL_FORMS"] = "0"
    add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        first_number=3,
        blocks=["Synthetic cassette added between requests."],
    )
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()
    assert rows(page) == {"A1": "0", "A2": "0", "A3": "0"}
    added = " ".join(m for m in notices(page) if "Not named by the form" in m)
    expected = {
        "known": {"A3"},
        "one-missing": {"A2", "A3"},
        "all-missing": {"A1", "A2", "A3"},
        "no-rows": set(),
    }
    assert set(re.findall(r"\bA\d+\b", added)) == expected[identities]


@pytest.mark.parametrize("target_count", ["0", "0.00", "1"])
def test_a_deferred_row_left_at_zero_does_not_direct_the_technician_to_cut_its_block(
    client, case, legacy, target_count
):
    address, data, last = legacy
    # Only A1 is to be cut from the first 500 rows. A501's numeric count is intact.
    # Only its hidden first number repeats.
    for index in range(1, 500):
        data[f"cut-{index}-count"] = "0"
    data["cut-500-first"] = ["1", "1"]
    data["cut-500-count"] = target_count
    refused = client.post(address, data)
    assert refused.status_code == 200 and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()
    carry = next(m for m in notices(refused) if f"A501 ({target_count})" in m)
    if str(last.pk) in visible_counts(refused):
        assert visible_counts(refused)[str(last.pk)] == "0"
        return
    # Submitting the 500 displayed rows records exactly the requested A1-1.
    assert client.post(address, rendered_inputs(refused.content.decode())).status_code == 302
    assert list(Slide.objects.values_list("block__number", "number")) == [(1, 1)]
    assert AuditEvent.objects.filter(action="slide.cut").count() == 1
    # If the recovery text directs a cut, follow its named page with its actual default count.
    directs_a_cut = re.search(r"\bCut A501 from", carry) is not None
    if directs_a_cut or target_count == "1":
        destination = url("cut", case.pk, last.pk)
        assert f'href="{destination}"' in client.get(url("slides", case.pk)).content.decode()
        ordinary = rendered_inputs(client.get(destination).content.decode())
        assert ordinary["count"] == ordinary["first"] == "1"
        assert client.post(destination, ordinary).status_code == 302
        assert list(
            Slide.objects.order_by("block__number").values_list("block__number", "number")
        ) == [
            (1, 1),
            (501, 1),
        ]
        assert AuditEvent.objects.filter(action="slide.cut").count() == 2
    if target_count == "1":
        assert "Cut slides page" in carry
    else:
        assert not directs_a_cut, (
            "The sole A501 count meant leave it for later. The directed individual save "
            "recorded A501-1.",
            carry,
        )


def test_carried_rows_with_positive_counts_have_distinct_listed_and_individual_destinations(
    client, case, legacy
):
    address, data, last = legacy
    for index in range(499):
        data[f"cut-{index}-count"] = "0"
    data.update(
        {
            "cut-499-count": "2",
            "cut-500-count": "3",
            "cut-499-first": ["1", "1"],
            "cut-500-first": ["1", "1"],
        }
    )
    refused = client.post(address, data)
    assert refused.status_code == 200 and not Slide.objects.exists()
    carry = next(m for m in notices(refused) if "A500 (2)" in m and "A501 (3)" in m)
    assert "on A500 below" in carry and "Cut A501 from" in carry
    shown = visible_counts(refused)
    assert shown[data["cut-499-block"]] == "0" and str(last.pk) not in shown
    corrected = rendered_inputs(refused.content.decode())
    corrected["cut-499-count"] = "2"
    assert client.post(address, corrected).status_code == 302
    dest = url("cut", case.pk, last.pk)
    assert f'href="{dest}"' in client.get(url("slides", case.pk)).content.decode()
    individual = rendered_inputs(client.get(dest).content.decode())
    individual["count"] = "3"
    assert client.post(dest, individual).status_code == 302
    assert list(
        Slide.objects.order_by("block__number", "number").values_list("block__number", "number")
    ) == [(500, 1), (500, 2), (501, 1), (501, 2), (501, 3)]
    assert AuditEvent.objects.filter(action="slide.cut").count() == 5


@pytest.mark.parametrize("index", ["unsorted-row", "unsorted\r\nrow"], ids=["hyphen", "line-break"])
def test_unidentified_row_still_announces_the_blocks_available_on_the_redraw(
    client, histotechnologist, case, blocks, he, index
):
    address, data = opened(client, histotechnologist, case)
    # Both originally drawn blocks are available. The returned form received only one
    # damaged row with an empty block value, so neither block was named by the post.
    common = {key: value for key, value in data.items() if not re.match(r"cut-\d+-", key)}
    common.update(
        {
            "cut-TOTAL_FORMS": "1",
            "cut-INITIAL_FORMS": "1",
            f"cut-{index}-block": "",
            f"cut-{index}-first": "1",
            f"cut-{index}-count": "6",
        }
    )
    refused = client.post(
        address, data=urlencode(common), content_type="application/x-www-form-urlencoded"
    )
    assert refused.status_code == 200 and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()
    assert refused.wsgi_request.POST[f"cut-{index}-count"] == "6"
    assert rows(refused) == {"A1": "0", "A2": "0"}
    added = " ".join(message for message in notices(refused) if "Not named by the form" in message)
    assert set(re.findall(r"\bA\d+\b", added)) == {"A1", "A2"}


@pytest.mark.parametrize("state", ["waiting", "cut", "withdrawn", "all-withdrawn"])
def test_carried_directions_match_the_eligible_destinations_on_this_page(
    client, supervisor, histotechnologist, case, blocks, he, state
):
    address, data = opened(client, histotechnologist, case)
    # A noncanonical but recognised row names A1 and has a positive count.
    for field in ("block", "first", "count"):
        data[f"cut-old-form-{field}"] = data.pop(f"cut-0-{field}")
    if state == "cut":
        cut_slides(
            actor=supervisor,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="initial",
            stain=he.pk,
        )
    if state in ("withdrawn", "all-withdrawn"):
        for block in blocks if state == "all-withdrawn" else blocks[:1]:
            withdraw_block(
                actor=supervisor,
                case_id=case.pk,
                block_id=block.pk,
                expected_revision=block.revision,
                reason="Synthetic withdrawal between requests.",
            )
    before = Slide.objects.count(), AuditEvent.objects.filter(action="slide.cut").count()
    refused = client.post(address, data)
    assert refused.status_code == 200
    assert before == (Slide.objects.count(), AuditEvent.objects.filter(action="slide.cut").count())
    messages = notices(refused)
    assert not any("Not named by the form" in message for message in messages)
    carry = next(message for message in messages if "A1 (2)" in message)
    assert "Cut slides page" not in carry
    if state == "waiting":
        assert rows(refused) == {"A1": "0", "A2": "4"}
        assert "on A1 below" in carry
    elif state == "all-withdrawn":
        assert not rows(refused) and "No block is left" in carry
    else:
        assert rows(refused) == {"A2": "4"}
        assert "None of the blocks they name is waiting" in carry
