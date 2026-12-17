"""Whole-case redraws preserve the quantities an operator has to reconcile."""

import re

import pytest

from core.models import AuditEvent
from histology.models import Slide
from histology.services import withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round3_redraw import button, main_text
from histology.tests.test_staining_review_round6_batch_rows import opened

blocks = bench.blocks
pytestmark = pytest.mark.django_db


def duplicate_row(data, layout, second):
    if layout == "repeated-controls":
        for field in ("block", "first", "count"):
            key = f"cut-0-{field}"
            data[key] = [data[key], second if field == "count" else data[key]]
        return
    index = "00" if layout == "index-alias" else "2"
    if index == "2":
        data["cut-TOTAL_FORMS"] = data["cut-INITIAL_FORMS"] = "3"
    for field in ("block", "first", "count"):
        data[f"cut-{index}-{field}"] = second if field == "count" else data[f"cut-0-{field}"]


@pytest.mark.parametrize(
    ("layout", "second"),
    [
        ("repeated-controls", "7"),
        ("index-alias", "7"),
        ("separate-row", "0"),
        ("separate-row", "7"),
    ],
)
def test_redrawn_batch_accounts_for_both_conflicting_quantities_before_a_retry_can_save(
    client, supervisor, case, blocks, he, layout, second
):
    address, data = opened(client, supervisor, case)
    duplicate_row(data, layout, second)
    before = AuditEvent.objects.filter(action="slide.cut").count()
    answer = client.post(address, data)
    assert answer.status_code == 200 and not Slide.objects.exists()
    assert AuditEvent.objects.filter(action="slide.cut").count() == before
    assert "incomplete or out of date" in main_text(answer)
    body = rendered_inputs(answer.content.decode())
    assert body["cut-1-block"] == str(blocks[1].pk) and body["cut-1-count"] == "4"
    retained = {
        str(row["count"].value())
        for row in answer.context["counts"]
        if str(row["block"].value()) == str(blocks[0].pk)
    }
    errors = answer.context["form"].non_field_errors().as_text()
    missing = {
        value
        for value in ("2", second)
        if value not in retained and re.search(rf"(?<![\w.]){value}(?![\w.])", errors) is None
    }
    # Either expose both quantities for reconciliation, or require a decision before saving.
    if missing:
        retry = client.post(address, body)
        assert retry.status_code != 302 and not Slide.objects.exists(), (
            f"The redraw omitted {missing}. A normal retry recorded "
            f"{[Slide.objects.filter(block=block).count() for block in blocks]} slides "
            f"and {AuditEvent.objects.filter(action='slide.cut').count() - before} cut events."
        )


@pytest.mark.parametrize("identity", ["duplicate", "missing"])
def test_retired_first_cut_explains_a_stray_quantity_without_telling_staff_to_reenter_it(
    client, supervisor, case, blocks, he, identity
):
    address, data = opened(client, supervisor, case)
    if identity == "duplicate":
        data["cut-1-block"] = data["cut-0-block"]
    else:
        del data["cut-1-block"]
    for block in blocks:
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Synthetic cassette withdrawn.",
        )
    before = AuditEvent.objects.filter(action="slide.cut").count()
    answer = client.post(address, data)
    assert answer.status_code == 200
    assert not answer.context["counts"].forms
    assert not button(answer, "Record slides")
    assert not Slide.objects.exists()
    assert AuditEvent.objects.filter(action="slide.cut").count() == before
    errors = answer.context["form"].non_field_errors().as_text()
    assert "No block of this case is waiting" in errors
    assert "4" in errors
    assert "Give these counts again on the blocks they are for" not in errors


@pytest.mark.parametrize("name", ["TOTAL_FORMS", "INITIAL_FORMS", "MIN_NUM_FORMS", "MAX_NUM_FORMS"])
def test_repeated_management_controls_are_explained_and_normal_retry_saves_both_counts(
    client, supervisor, case, blocks, he, name
):
    address, data = opened(client, supervisor, case)
    key = f"cut-{name}"
    data[key] = [data[key], data[key]]
    answer = client.post(address, data)
    assert answer.status_code == 200 and not Slide.objects.exists()
    assert "incomplete or out of date" in main_text(answer)
    body = rendered_inputs(answer.content.decode())
    assert [
        body[f"cut-{field}"]
        for field in ("TOTAL_FORMS", "INITIAL_FORMS", "MIN_NUM_FORMS", "MAX_NUM_FORMS")
    ] == ["2", "2", "0", "500"]
    assert [body[f"cut-{i}-count"] for i in range(2)] == ["2", "4"]
    assert client.post(address, body).status_code == 302
    assert [Slide.objects.filter(block=block).count() for block in blocks] == [2, 4]


@pytest.mark.parametrize("name", ["MIN_NUM_FORMS", "MAX_NUM_FORMS"])
@pytest.mark.parametrize("empty", ["missing", "blank"])
def test_absent_advisory_limit_allows_a_legitimate_single_save(
    client, supervisor, case, blocks, he, name, empty
):
    address, data = opened(client, supervisor, case)
    if empty == "missing":
        del data[f"cut-{name}"]
    else:
        data[f"cut-{name}"] = ""
    assert client.post(address, data).status_code == 302
    assert [Slide.objects.filter(block=block).count() for block in blocks] == [2, 4]
