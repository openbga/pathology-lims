"""Cell blocks share the grossing page's history, withdrawal and numbering."""

import pytest
from django.urls import reverse

from core.models import AccessKind, AccessRecord
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from histology.cytology import record_cell_block
from histology.models import Block, Grossing
from histology.tests.test_cytology import block_args
from histology.tests.test_pages import gross_post

pytestmark = pytest.mark.django_db


def test_show_block_before_grossing_and_preserve_its_history(
    client, screener, assistant, cyto_parts, cyto_case, case
):
    part = cyto_parts[0]
    block = record_cell_block(**block_args(screener, part))
    url = reverse("histology:case", args=[cyto_case.pk])
    withdrawal = reverse("histology:withdraw", args=[cyto_case.pk, block.pk])
    client.force_login(screener)
    initial = client.get(url)
    assert "no-store" in initial["Cache-Control"]
    assert AccessRecord.objects.filter(
        kind=AccessKind.RECORD,
        account=screener,
        object_type="cases.case",
        object_id=str(cyto_case.pk),
        patient_at_read_id=cyto_case.patient_id,
    ).exists()
    assert block.content_note.encode() in initial.content and b"Block A1 created" in initial.content
    assert (
        b"without a gross description" in initial.content
        and b"parts to gross" not in initial.content
    )
    assert withdrawal.encode() not in initial.content
    assert client.get(withdrawal).status_code == 403
    client.force_login(assistant)
    assert (
        b"without a gross description"
        not in client.get(reverse("histology:case", args=[case.pk])).content
    )
    assert withdrawal.encode() in client.get(url).content
    response = client.post(withdrawal, {"expected_revision": "1", "reason": "Recorded twice."})
    assert response.status_code == 302
    history = client.get(url)
    assert b"Recorded twice." in history.content and b"Block A1 withdrawn" in history.content
    assert not Grossing.objects.exists()
    form = reverse("histology:gross", args=[cyto_case.pk, part.pk])
    opened = client.get(form)
    assert opened.context["first"] == 2 and b"Block A2" in opened.content
    assert b"at least one" in client.post(form, gross_post(part, first_number="2")).content
    assert client.post(form, gross_post(part, "Next block", first_number="2")).status_code == 302
    assert list(Block.objects.values_list("number", flat=True)) == [1, 2]


@pytest.mark.parametrize(
    "change", [{}, {"add_block": "1"}, {"description": ""}, {"first_number": "bad"}]
)
def test_cell_block_added_while_form_open_refreshes_numbers_and_keeps_notes(
    client, screener, assistant, cyto_parts, change
):
    part = cyto_parts[0]
    client.force_login(assistant)
    url = reverse("histology:gross", args=[part.case_id, part.pk])
    form = client.get(url).context["form"]
    assert form["first_number"].value() == 1
    record_cell_block(**block_args(screener, part))
    post = gross_post(part, "Typed note", description="Example description.", first_number="1")
    response = client.post(url, post | change)
    assert response.status_code == 200 and not Grossing.objects.exists()
    assert Block.objects.count() == 1
    form = response.context["form"]
    assert form.non_field_errors() and form["first_number"].value() == "2"
    assert response.context["formset"].forms[0]["content_note"].value() == "Typed note"
    assert b"Block A2" in response.content
    if "add_block" in change:
        assert b"Block A3" in response.content
    post["first_number"] = "2"
    assert client.post(url, post).status_code == 302
    assert list(Block.objects.values_list("number", "content_note")) == [
        (1, "Example A"),
        (2, "Typed note"),
    ]


def test_existing_active_block_counts_without_an_additional_row(
    client, assistant, screener, cyto_parts
):
    part = cyto_parts[0]
    record_cell_block(**block_args(screener, part))
    client.force_login(assistant)
    url = reverse("histology:gross", args=[part.case_id, part.pk])
    page = client.get(url)
    assert b"Active cell blocks count toward submission" in page.content
    data = gross_post(part, "", first_number="2")
    refused = client.post(url, data | {"submission": "none"})
    assert "has blocks" in refused.context["form"].errors["submission"][0]
    assert client.post(url, data).status_code == 302
    assert Grossing.objects.get().part_id == part.pk and Block.objects.count() == 1
