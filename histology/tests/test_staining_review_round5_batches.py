"""First-cut forms retain the quantities the field accepts and use first-cut numbers only."""

import re

import pytest

from core.models import AuditEvent
from histology.forms import BlockCountForm
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide
from histology.services import add_blocks
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, main_text

blocks = bench.blocks
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("typed_count", ["4", "4.0"])
def test_a_valid_count_beyond_the_old_batch_limit_is_retained_or_named(
    client, supervisor, case, parts, blocks, he, typed_count
):
    for first, size in ((3, 200), (203, 200), (403, 99)):
        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=first,
            blocks=["Example cassette"] * size,
        )
    last = Block.objects.get(part=parts[0], number=501)
    assert BlockCountForm.base_fields["count"].clean(typed_count) == 4
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    body = rendered_inputs(client.get(address).content.decode())
    # The previous uncapped form listed A501 in the same row format.
    for i in range(1, 500):
        body[f"cut-{i}-count"] = "0"
    body.update(
        {
            "cut-TOTAL_FORMS": "501",
            "cut-INITIAL_FORMS": "501",
            "cut-500-block": str(last.pk),
            "cut-500-first": "1",
            "cut-500-count": typed_count,
        }
    )
    page = client.post(address, body)
    assert page.status_code == 200 and not Slide.objects.exists()
    display = rendered_inputs(page.content.decode())
    rows = {
        display[f"cut-{n}-block"]: display[f"cut-{n}-count"]
        for n in range(int(display["cut-TOTAL_FORMS"]))
    }
    if str(last.pk) in rows:
        assert BlockCountForm.base_fields["count"].clean(rows[str(last.pk)]) == 4
        return
    if re.search(r"\bA501\b.{0,45}\b4(?:\.0)?\b", main_text(page)):
        return
    saved = client.post(address, display)
    assert saved.status_code != 302 or Slide.objects.filter(block=last).count() == 4, (
        "A501's four slides disappeared on redraw; only the remaining batch was recorded.",
        list(Slide.objects.values_list("block__number", "number")),
    )


@pytest.mark.parametrize("first_row_count", ["1", "0"])
def test_first_cut_address_refuses_a_nonfirst_claim_even_if_it_matches_the_next_number(
    client, supervisor, case, blocks, he, first_row_count
):
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    body = rendered_inputs(client.get(address).content.decode())
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 1)],
        kind="initial",
        stain=he.pk,
    )
    body["cut-0-first"] = "2"
    body["cut-0-count"] = first_row_count
    before = AuditEvent.objects.count()
    page = client.post(address, body)
    assert (
        page.status_code,
        list(
            Slide.objects.order_by("block__number", "number").values_list("block__number", "number")
        ),
        AuditEvent.objects.count() - before,
    ) == (200, [(1, 1)], 0)
    assert "incomplete or out of date" in main_text(page)


@pytest.mark.parametrize(
    "damaged_field,value",
    [
        ("cut-TOTAL_FORMS", ""),
        ("cut-TOTAL_FORMS", "unavailable"),
        ("cut-TOTAL_FORMS", None),
        ("cut-INITIAL_FORMS", None),
        ("cut-INITIAL_FORMS", "unavailable"),
    ],
)
def test_incomplete_row_management_preserves_identifiable_counts_and_explains_the_refusal(
    client, supervisor, case, blocks, he, damaged_field, value
):
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    body = rendered_inputs(client.get(address).content.decode())
    body["cut-0-count"], body["cut-1-count"] = "2", "4"
    if value is None:
        del body[damaged_field]
    else:
        body[damaged_field] = value
    page = client.post(address, body)
    assert page.status_code == 200 and not Slide.objects.exists()
    form = rendered_inputs(page.content.decode())
    actual = dict(
        (form[f"cut-{n}-block"], form[f"cut-{n}-count"])
        for n in range(int(form["cut-TOTAL_FORMS"]))
    )
    assert (
        actual == {str(blocks[0].pk): "2", str(blocks[1].pk): "4"},
        bool(page.context["form"].errors or page.context["counts"].total_error_count()),
    ) == (True, True), (actual, page.context["form"].errors)
    assert "incomplete or out of date" in main_text(page)


@pytest.mark.parametrize("blank_stain", [True, False])
def test_empty_first_cut_form_refuses_without_requesting_unavailable_entries(
    client, supervisor, case, blocks, he, blank_stain
):
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    body = rendered_inputs(client.get(address).content.decode())
    if blank_stain:
        body["stain"] = ""
    else:
        body["cut-0-count"] = body["cut-1-count"] = "0"
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(block.pk, 1, 1) for block in blocks],
        kind="initial",
        stain=he.pk,
    )
    before = AuditEvent.objects.count()
    page = client.post(address, body)
    assert page.status_code == 200 and not button(page, "Record slides")
    assert not page.context["counts"].forms and AuditEvent.objects.count() == before
    text = main_text(page)
    assert "Give how many slides to cut" not in text and "Choose the stain" not in text, text
