"""The largest advertised work claim follows the same range in the form, redraw and service."""

import pytest
from django.core.exceptions import ValidationError

from core.models import AuditEvent
from histology.checking import WORK_MOVED, histology_work, send_back
from histology.forms import SendBackForm
from histology.models import SendBack
from histology.redraw import claim_given
from histology.tests import test_staining_concurrency as bench

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "number,valid",
    [(-1, False), (0, True), (2**31, True), (2**63 - 1, True), (2**63, False)],
)
def test_hidden_work_range_agrees_with_the_service_under_the_case_lock(
    case, ready, pathologist, number, valid
):
    # These supplies test the input range. The actual work on this small fixture is different.
    # A valid stale value must reach the stale-work check. An invalid value is a field error.
    assert number != histology_work(case.pk)
    reason = "Review the example."
    data = {"seen_handoffs": "0", "seen_work": str(number), "reason": reason}
    form = SendBackForm(data)
    assert form.is_valid() == valid
    assert claim_given(form.fields["seen_work"], str(number)) == valid
    with pytest.raises(ValidationError) as error:
        send_back(
            actor=pathologist, case_id=case.pk, seen_handoffs=0, seen_work=number, reason=reason
        )
    if valid:
        assert error.value.messages == [WORK_MOVED]
    else:
        assert set(error.value.message_dict) == {"seen_work"}
    assert not SendBack.objects.filter(case=case).exists()
    assert not AuditEvent.objects.filter(action="case.sent_back").exists()
