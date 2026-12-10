"""The case-wide send-back claim must accommodate sums of valid per-record revisions."""

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F

from core.models import AuditEvent
from histology.checking import histology_work, send_back
from histology.models import Grossing, SendBack
from histology.services import correct_grossing
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("entry", ["form", "service"])
def test_a_new_send_back_can_use_every_work_claim_the_case_issues(
    client,
    case,
    ready,
    supervisor,
    pathologist,
    entry,
):
    # Model a long correction history without creating billions of audit records. Both
    # individual revisions stay within the ordinary range of a PostgreSQL integer.
    records = list(Grossing.objects.filter(part__case=case).order_by("part__sequence"))
    maximum = 2**31 - 1
    gap = maximum - histology_work(case.pk)
    for record, increment in zip(records, [gap // 2, gap - gap // 2], strict=True):
        Grossing.objects.filter(pk=record.pk).update(revision=F("revision") + increment)
    assert histology_work(case.pk) == maximum
    with transaction.atomic():
        saved = send_back(
            actor=pathologist,
            case_id=case.pk,
            seen_work=maximum,
            seen_handoffs=0,
            reason="Check the synthetic case at the boundary.",
        )
        assert SendBack.objects.filter(pk=saved.pk).exists()
        transaction.set_rollback(True)
    gross = records[0]
    gross.refresh_from_db()
    correct_grossing(
        actor=supervisor,
        case_id=case.pk,
        part_id=gross.part_id,
        expected_revision=gross.revision,
        reason="Example correction.",
        description="Revised synthetic description.",
        submission=gross.submission,
        tissue_kept=gross.tissue_kept,
        inking=gross.inking,
        decalcification=gross.decalcification,
    )
    current = histology_work(case.pk)
    assert current == maximum + 1
    if entry == "service":
        try:
            send_back(
                actor=pathologist,
                case_id=case.pk,
                seen_work=current,
                seen_handoffs=0,
                reason="Review the new gross description.",
            )
        except ValidationError as exc:
            pytest.fail(f"The service refused its own current work claim {current}: {exc}")
    else:
        client.force_login(pathologist)
        address = url("send-back", case.pk)
        answers = []
        notices = []
        for _ in range(2):
            page = client.get(address)
            data = rendered_inputs(page.content.decode())
            assert int(data["seen_work"]) == current
            reply = client.post(address, {**data, "reason": "Review the new gross description."})
            answers.append(reply.status_code)
            if reply.status_code == 302:
                break
            notices.append(dict(reply.context["form"].errors))
        assert 302 in answers, (current, answers, notices)
    assert SendBack.objects.filter(case=case).count() == 1
    assert AuditEvent.objects.filter(action="case.sent_back").count() == 1
