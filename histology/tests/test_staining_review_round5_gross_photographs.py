"""A send-back decision reflects an intervening change to the case's grossing record."""

import pytest

from attachments.services import withdraw_attachment
from cases.status import status_of
from core.models import AuditEvent
from histology.checking import histology_work
from histology.models import SendBack
from histology.selectors import part_grossings
from histology.services import add_photographs
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_services import photo
from histology.tests.test_staining_review_round2 import url

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("change", ["add", "withdraw"])
def test_an_open_send_back_form_reflects_a_change_to_the_part_gross_photographs(
    client,
    pathologist,
    supervisor,
    assistant,
    case,
    ready,
    parts,
    change,
):
    def add():
        return add_photographs(
            actor=assistant, case_id=case.pk, part_id=parts[0].pk, files=[photo("example.png")]
        )[0]

    if change == "withdraw":
        existing = add()
    address = url("send-back", case.pk)
    client.force_login(pathologist)
    original = rendered_inputs(client.get(address).content.decode())
    before_photos = part_grossings(pathologist, case.pk)[parts[0].pk].photographs
    if change == "add":
        add()
        reason = "Please add the missing gross photograph of part A."
    else:
        withdraw_attachment(actor=supervisor, attachment_id=existing.pk, reason="Wrong example.")
        reason = "Please review the available gross photograph of part A."
    after_photos = part_grossings(pathologist, case.pk)[parts[0].pk].photographs
    assert before_photos != after_photos
    assert status_of(pathologist, case) == "ready_for_review"
    assert not SendBack.objects.filter(case=case).exists()
    answer = client.post(address, {**original, "reason": reason})
    count = SendBack.objects.filter(case=case).count()
    events = AuditEvent.objects.filter(action="case.sent_back").count()
    assert (answer.status_code, count, events) == (200, 0, 0), (
        change,
        original["seen_work"],
        histology_work(case.pk),
        answer.status_code,
        count,
        events,
    )
