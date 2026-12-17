"""First-cut recovery when an entered row competes for the last visible place."""

import pytest

from core.models import AuditEvent
from histology.models import Slide
from histology.services import add_blocks, gross_part
from histology.tests import test_staining_review_round7_batch_deferral as previous
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url

blocks = previous.blocks
legacy = previous.legacy
pytestmark = pytest.mark.django_db


def visible_counts(response):
    fields = rendered_inputs(response.content.decode())
    return {
        fields[f"cut-{i}-block"]: fields[f"cut-{i}-count"]
        for i in range(int(fields["cut-TOTAL_FORMS"]))
    }


def record_from_slides(client, case, block, amount):
    index = client.get(url("slides", case.pk))
    address = url("cut", case.pk, block.pk)
    assert f'href="{address}"' in index.content.decode()
    data = rendered_inputs(client.get(address).content.decode())
    assert data["first"] == "1"
    data["count"] = str(amount)
    assert client.post(address, data).status_code == 302
    assert list(Slide.objects.order_by("number").values_list("block_id", "number")) == [
        (block.pk, number) for number in range(1, amount + 1)
    ]
    assert AuditEvent.objects.filter(action="slide.cut").count() == amount


@pytest.mark.parametrize(
    ("first_entry", "deferred"),
    [("51", "A1"), ("51.0", "A1"), ("-1", "A1"), ("2.5", "A1"), ("50", "A501")],
)
def test_a_usable_cut_count_has_priority_over_every_entry_outside_the_row_limits(
    client, case, legacy, first_entry, deferred
):
    address, data, last = legacy
    data.update({"cut-0-count": first_entry, "cut-500-count": "4"})
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()
    counts = visible_counts(page)
    assert len(counts) == 500
    advice = " ".join(page.context["form"].non_field_errors())
    if str(last.pk) not in counts:
        assert "A501 (4)" in advice and "Cut slides page" in advice
        # Follow the advertised route and verify which block actually receives the slides.
        record_from_slides(client, case, last, 4)
    else:
        assert counts[str(last.pk)] == "4"
    if deferred == "A1":
        assert str(last.pk) in counts and f"A1 ({first_entry})" in advice, (
            "The form must prefer four recordable slides over a row needing a correction.",
            counts.get(data["cut-0-block"]),
            counts.get(str(last.pk)),
            advice,
        )
    else:
        assert counts[data["cut-0-block"]] == first_entry and str(last.pk) not in counts


@pytest.mark.parametrize("add_earlier_block", [False, True])
def test_a_named_damaged_row_can_be_reconciled_after_the_case_acquires_its_501st_block(
    client, supervisor, case, parts, blocks, he, add_earlier_block
):
    # Use the real 500-row limit for GET, POST and every subsequent page.
    gross_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[1].pk,
        submission="entire",
        description="Synthetic part B.",
        tissue_kept=False,
        blocks=["Synthetic cassette"] * 200,
    )
    for start, qty in ((201, 200), (401, 98)):
        batch = add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[1].pk,
            first_number=start,
            blocks=["Synthetic cassette"] * qty,
        )
    target = batch[-1]
    assert target.number == 498
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    original = rendered_inputs(client.get(address).content.decode())
    assert original["cut-TOTAL_FORMS"] == "500" and original["cut-499-block"] == str(target.pk)
    for i in range(499):
        original[f"cut-{i}-count"] = "0"
    original["cut-499-count"] = ["2", "4"]
    if add_earlier_block:
        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=3,
            blocks=["Synthetic added cassette"],
        )
    page = client.post(address, original)
    assert page.status_code == 200 and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()
    advice = " ".join(page.context["form"].non_field_errors())
    assert "B498 (2, 4)" in advice
    counts = visible_counts(page)
    if str(target.pk) in counts:
        assert counts[str(target.pk)] == "0"
        data = rendered_inputs(page.content.decode())
        index = next(i for i in range(500) if data[f"cut-{i}-block"] == str(target.pk))
        data[f"cut-{index}-count"] = "4"
        assert client.post(address, data).status_code == 302
        assert list(Slide.objects.order_by("number").values_list("block_id", "number")) == [
            (target.pk, n) for n in range(1, 5)
        ]
        assert AuditEvent.objects.filter(action="slide.cut").count() == 4
        return
    # The intact rows all explicitly said zero. Leaving them as requested cannot free a place.
    again = client.post(address, rendered_inputs(page.content.decode()))
    assert again.status_code == 200 and str(target.pk) not in visible_counts(again)
    assert str(target.pk) not in visible_counts(client.get(address))
    assert not Slide.objects.exists() and not AuditEvent.objects.filter(action="slide.cut").exists()
    record_from_slides(client, case, target, 4)
    assert "Cut slides page" in advice or f'href="{url("cut", case.pk, target.pk)}"' in (
        page.content.decode()
    ), (
        "The redraw tells the operator to give B498's count again but omits its row and route.",
        advice,
    )
