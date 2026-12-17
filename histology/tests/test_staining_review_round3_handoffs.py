"""Repeated real form submissions with and without an intervening resolution of a hold."""

import pytest
from django.core.exceptions import ValidationError

from cases.status import status_of
from core.models import AuditEvent
from histology.checking import mark_ready_again, record_stained
from histology.models import SendBack
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import REASON, button, cut, hold, reject

blocks = bench.blocks
ready = bench.ready
slide = bench.slide
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("reason", [REASON, ""])
def test_replaying_the_last_displayed_form_requires_the_reviewer_to_have_seen_ready(
    client, pathologist, supervisor, case, ready, blocks, he, reason
):
    address = url("send-back", case.pk)
    client.force_login(pathologist)
    original = rendered_inputs(client.get(address).content.decode())
    old_hold = hold(supervisor, case)
    mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=old_hold.pk)
    extra = cut(supervisor, case, blocks[0], 2, he)
    first = client.post(address, {**original, "reason": reason})
    assert first.context["case"].status == "in_histology" and not button(
        first, "Send back to histology"
    )
    # Send only inputs from the returned HTML. A retired page may legitimately have no form.
    retired = rendered_inputs(first.content.decode())
    if 'name="reason"' not in first.content.decode():
        return
    replay = {**retired, "reason": REASON}
    repeat = client.post(address, replay)
    assert repeat.status_code == 200 and not button(repeat, "Send back to histology")
    reject(supervisor, case, extra)
    assert status_of(supervisor, case) == "ready_for_review"
    # This is the identical preceding POST, as on a browser reload of the refused submission.
    audit = AuditEvent.objects.filter(action="case.sent_back").count()
    client.post(address, replay)
    assert (
        SendBack.objects.filter(case=case).count(),
        AuditEvent.objects.filter(action="case.sent_back").count(),
    ) == (1, audit)


@pytest.mark.parametrize("reason", [REASON, ""])
def test_open_hold_cannot_be_replaced_by_a_retired_form_as_slide_work_finishes(
    client, pathologist, supervisor, case, ready, blocks, he, reason
):
    address = url("send-back", case.pk)
    client.force_login(pathologist)
    data = rendered_inputs(client.get(address).content.decode())
    held = hold(supervisor, case)
    extra = cut(supervisor, case, blocks[0], 2, he)
    record_stained(actor=supervisor, case_id=case.pk, slides=[extra.pk])
    with pytest.raises(ValidationError):
        mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=held.pk)
    rejection = client.post(address, {**data, "reason": reason})
    assert not button(rejection, "Send back to histology")
    retired = {**rendered_inputs(rejection.content.decode()), "reason": REASON}
    reject(supervisor, case, extra)
    assert status_of(supervisor, case) == "in_histology"
    assert not button(client.post(address, retired), "Send back to histology")
    mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=held.pk)
    for _ in range(2):
        permitted = client.post(address, retired)
        assert permitted.status_code == 200 and button(permitted, "Send back to histology")
        assert status_of(supervisor, case) == "ready_for_review" and SendBack.objects.count() == 1
    reviewed = rendered_inputs(permitted.content.decode())
    assert client.post(address, {**reviewed, "reason": REASON}).status_code == 302
    assert SendBack.objects.count() == 2
