"""Ordinary bench changes between drawing and resubmitting the whole-case form."""

import re

import pytest

from histology.models import Block, Slide
from histology.services import add_blocks, gross_part, withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_cutting import rename
from histology.tests.test_staining_review_round3_redraw import button, cut, main_text

blocks = bench.blocks
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("field_error", [True, False])
def test_reordered_full_batch_accounts_for_counts_on_still_eligible_blocks(
    client,
    supervisor,
    histotechnologist,
    case,
    parts,
    blocks,
    he,
    field_error,
):
    b = parts[1]
    gross_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=b.pk,
        description="Example part B.",
        submission="entire",
        tissue_kept=False,
        blocks=["Example section"] * 200,
    )
    for start, count in [(201, 200), (401, 98)]:
        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=b.pk,
            first_number=start,
            blocks=["Example section"] * count,
        )
    last = Block.objects.get(part=b, number=498)
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    assert data["cut-TOTAL_FORMS"] == "500" and data["cut-499-block"] == str(last.pk)
    for i in range(500):
        data[f"cut-{i}-count"] = "0"
    data["cut-0-count"] = "1"
    data["cut-499-count"] = "4"
    add_blocks(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        first_number=3,
        blocks=["Example section added to part A"],
    )
    if field_error:
        data["kind"] = ""
    else:
        rename(supervisor, he, "Revised example stain")
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.exists()
    fresh = rendered_inputs(page.content.decode())
    counts = {
        fresh[f"cut-{i}-block"]: fresh[f"cut-{i}-count"]
        for i in range(int(fresh["cut-TOTAL_FORMS"]))
    }
    if counts.get(str(last.pk)) == "4":
        return
    # A form may defer this row, provided it explicitly accounts for the operator's entry.
    if re.search(r"\bB498\b.{0,60}\b4\b|\b4\b.{0,60}\bB498\b", main_text(page)):
        return
    fresh["kind"] = "initial"
    result = client.post(address, fresh)
    assert result.status_code != 302 or Slide.objects.filter(block=last).count() == 4, (
        "B498 and count 4 disappeared; saved (block id, slide number)",
        list(Slide.objects.values_list("block_id", "number")),
    )


def test_an_open_501_row_form_from_before_the_limit_keeps_its_last_requested_count(
    client,
    supervisor,
    histotechnologist,
    case,
    parts,
    blocks,
    he,
):
    # The previous revision rendered every existing block as an initial form, including A501.
    for start, count in [(3, 200), (203, 200), (403, 99)]:
        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=start,
            blocks=["Synthetic example section"] * count,
        )
    last = Block.objects.get(part=parts[0], number=501)
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    assert data["cut-TOTAL_FORMS"] == "500"
    for i in range(1, 500):
        data[f"cut-{i}-count"] = "0"
    data.update(
        {
            "cut-TOTAL_FORMS": "501",
            "cut-INITIAL_FORMS": "501",
            "cut-500-block": str(last.pk),
            "cut-500-first": "1",
            "cut-500-count": "4",
        }
    )
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.exists()
    if "A501" in main_text(page):
        return
    # A general display-limit note does not account for the four slides already entered on A501.
    fresh = rendered_inputs(page.content.decode())
    result = client.post(address, fresh)
    assert result.status_code != 302 or Slide.objects.filter(block=last).count() == 4, (
        result.status_code,
        list(Slide.objects.values_list("block_id", "number")),
    )


@pytest.mark.parametrize("when", ["get", "post"])
def test_no_eligible_rows_does_not_say_withdrawn_blocks_have_slides(
    client,
    histotechnologist,
    supervisor,
    case,
    blocks,
    he,
    when,
):
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    for block in blocks:
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Synthetic empty cassette.",
        )
    if when == "get":
        page = client.get(address, follow=True)
        message = " ".join(str(item) for item in page.context["messages"])
    else:
        page = client.post(address, data)
        message = main_text(page)
    assert not button(page, "Record slides") and not Slide.objects.exists()
    assert "every block of this case has slides" not in message.lower(), message


def test_retired_whole_case_form_does_not_instruct_the_technician_to_save_again(
    client,
    supervisor,
    histotechnologist,
    case,
    blocks,
    he,
):
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    for block in blocks:
        cut(supervisor, case, block, 1, he)
    rename(supervisor, he, "Revised example stain")
    page = client.post(address, data)
    assert page.status_code == 200 and not button(page, "Record slides")
    assert len(page.context["counts"].forms) == 0
    assert "then save again" not in main_text(page).lower()


def test_first_cut_form_explains_why_a_missing_number_prevented_a_save(
    client,
    histotechnologist,
    case,
    blocks,
    he,
):
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    del data["cut-0-first"]
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.exists()
    assert button(page, "Record slides")
    assert (
        page.context["form"].errors
        or page.context["counts"].total_error_count()
        or list(page.context["messages"])
    ), "A recordable form returned with no error or refusal notice."
