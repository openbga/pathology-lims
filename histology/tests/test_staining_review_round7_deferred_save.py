"""A named first-cut count left for a second save must be reachable after correcting the form."""

import pytest

from core.models import AuditEvent
from histology import microtomy_views
from histology.models import Slide
from histology.services import add_blocks
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import main_text

blocks = bench.blocks
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("first_entry", ["", "0"])
def test_an_entered_first_cut_on_block_501_remains_reachable_after_other_counts_are_zero(
    client, monkeypatch, supervisor, case, parts, blocks, he, first_entry
):
    part = parts[0]
    for first, count in ((3, 200), (203, 200), (403, 99)):
        added = add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=part.pk,
            first_number=first,
            blocks=["Synthetic cassette"] * count,
        )
    last = added[-1]
    assert last.number == 501
    client.force_login(supervisor)
    address = url("cut-case", case.pk)
    with monkeypatch.context() as old_page:
        # Reconstruct the GET from before the 500-row limit, as in the archived Chromium proof.
        old_page.setattr(microtomy_views, "MAX_ROWS", 501)
        data = rendered_inputs(client.get(address).content.decode())
    assert data["cut-500-block"] == str(last.pk)
    data["cut-0-count"] = first_entry
    data["cut-500-count"] = "4"
    answer = client.post(address, data)
    assert answer.status_code == 200 and not Slide.objects.filter(part=part).exists()

    def leave_others_for_later(response):
        fields = rendered_inputs(response.content.decode())
        editable = False
        for i in range(int(fields["cut-TOTAL_FORMS"])):
            is_target = fields[f"cut-{i}-block"] == str(last.pk)
            fields[f"cut-{i}-count"] = "4" if is_target else "0"
            editable |= is_target
        return fields, editable

    save_address = address
    fields, listed = leave_others_for_later(answer)
    if not listed:
        assert "A501 (4)" in main_text(answer)
        # The form says to record the count on a second save. All earlier blocks are to be left
        # for later, a documented operation. Changing them to zero should not require a dummy cut.
        corrected = client.post(address, fields)
        assert corrected.status_code == 200 and not Slide.objects.filter(part=part).exists()
        fields, listed = leave_others_for_later(corrected)
        if not listed:
            reopened = client.get(address)
            fields, listed = leave_others_for_later(reopened)
        if not listed:
            # Directing the technician to the working per-block form would also give them
            # a way to act without recording an unwanted slide from a different block.
            save_address = url("cut", case.pk, last.pk)
            guidance = any(
                f'href="{save_address}"' in page.content.decode()
                or ("A501" in main_text(page) and "Cut slides from block" in main_text(page))
                for page in (answer, corrected, reopened)
            )
            fields = rendered_inputs(client.get(save_address).content.decode())
            fields["count"] = "4"
            assert client.post(save_address, fields).status_code == 302
            assert list(Slide.objects.order_by("number").values_list("block_id", "number")) == [
                (last.pk, n) for n in range(1, 5)
            ]
            assert AuditEvent.objects.filter(action="slide.cut").count() == 4
            assert guidance, (
                "The promised second save is unreachable on the returned and reopened batch. "
                "The independent block form recorded exactly the requested work, but none "
                "of the batch pages directed the technician to it."
            )
            return
    assert client.post(save_address, fields).status_code == 302
    assert list(Slide.objects.order_by("number").values_list("block_id", "number")) == [
        (last.pk, number) for number in range(1, 5)
    ]
    assert AuditEvent.objects.filter(action="slide.cut").count() == 4
