"""Legacy first-cut forms can contain one more row than a redraw can display."""

from unittest.mock import patch

import pytest

from histology import microtomy_views
from histology.models import Block, Slide
from histology.services import add_blocks
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url

blocks = bench.blocks
pytestmark = pytest.mark.django_db


@pytest.fixture
def legacy(client, supervisor, case, parts, blocks, he):
    for first, size in ((3, 200), (203, 200), (403, 99)):
        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=first,
            blocks=["Example cassette"] * size,
        )
    last = Block.objects.get(part=parts[0], number=501)
    address = url("cut-case", case.pk)
    client.force_login(supervisor)
    # Recreate the earlier GET, then restore the candidate's own limit for the POST.
    with patch.object(microtomy_views, "MAX_ROWS", 501):
        body = rendered_inputs(client.get(address).content.decode())
    assert body["cut-TOTAL_FORMS"] == "501" and body["cut-500-block"] == str(last.pk)
    return address, body, last


@pytest.mark.parametrize("entry", ["2.5", "-3", "51", "4"])
def test_a_deferred_nonzero_count_is_named_exactly_when_500_earlier_counts_are_kept(
    client, legacy, entry
):
    address, body, last = legacy
    body["cut-500-count"] = entry
    answer = client.post(address, body)
    assert answer.status_code == 200 and not Slide.objects.exists()
    rows = answer.context["counts"]
    assert len(rows) == 500 and all(str(row["count"].value()) == "1" for row in rows)
    assert all(str(row["block"].value()) != str(last.pk) for row in rows)
    assert f"A501 ({entry})" in answer.context["form"].non_field_errors().as_text()


@pytest.mark.parametrize("zero", ["0", "0.00", "-0"])
def test_zero_spellings_free_a_slot_for_an_invalid_count_requiring_correction(client, legacy, zero):
    address, body, last = legacy
    body["cut-1-count"] = zero
    body["cut-500-count"] = "2.5"
    answer = client.post(address, body)
    assert answer.status_code == 200 and not Slide.objects.exists()
    rows = {str(row["block"].value()): row for row in answer.context["counts"]}
    assert len(rows) == 500
    assert body["cut-1-block"] not in rows
    last_row = rows[str(last.pk)]
    assert last_row["count"].value() == "2.5" and last_row["count"].errors


def test_a_deferred_missing_count_is_never_presented_as_an_operator_entered_quantity(
    client, legacy
):
    address, body, last = legacy
    del body["cut-500-count"]
    answer = client.post(address, body)
    assert answer.status_code == 200 and not Slide.objects.exists()
    rows = {str(row["block"].value()): row for row in answer.context["counts"]}
    errors = answer.context["form"].non_field_errors().as_text()
    if str(last.pk) in rows:
        assert rows[str(last.pk)]["count"].errors
        return
    assert "A501" in errors
    assert "A501 (None)" not in errors, errors
