"""Positive controls for fresh send-back claims, independent cases and the case lock."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction

from cases.status import status_of
from core.models import AuditEvent
from histology.checking import (
    handoffs,
    histology_work,
    mark_ready_again,
    record_checked,
    record_stained,
    send_back,
)
from histology.microtomy import cut_again, prepare_from_part
from histology.models import Grossing, SendBack
from histology.services import add_blocks, correct_grossing, gross_part, withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests import test_staining_review_round2 as archived
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import cut, reject

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
demo_case = archived.demo_case
pytestmark = pytest.mark.django_db(transaction=True)


def correct(actor, gross, description):
    gross.refresh_from_db()
    return correct_grossing(
        actor=actor,
        case_id=gross.part.case_id,
        part_id=gross.part_id,
        expected_revision=gross.revision,
        reason="Example correction.",
        submission=gross.submission,
        tissue_kept=gross.tissue_kept,
        description=description,
        inking=gross.inking,
        decalcification=gross.decalcification,
    )


def test_case_work_advances_at_each_grossing_block_and_slide_step(supervisor, case, parts, he):
    actor = {"actor": supervisor, "case_id": case.pk}
    assert histology_work(case.pk) == 0
    readings = [0]

    def sample():
        readings.append(histology_work(case.pk))
        assert readings[-1] > readings[-2], readings

    gross, first = gross_part(
        **actor,
        part_id=parts[0].pk,
        description="Initial example.",
        submission="entire",
        tissue_kept=False,
        blocks=["First example"],
    )
    sample()
    gross_part(
        **actor,
        part_id=parts[1].pk,
        description="Second example.",
        submission="none",
        tissue_kept=False,
        blocks=[],
    )
    sample()
    correct(supervisor, gross, "Updated example.")
    sample()
    correct(supervisor, gross, "Initial example.")
    sample()
    second = add_blocks(**actor, part_id=parts[0].pk, first_number=2, blocks=["Extra example"])[0]
    sample()
    withdraw_block(
        **actor,
        block_id=second.pk,
        expected_revision=second.revision,
        reason="Empty example cassette.",
    )
    sample()
    slide = cut(supervisor, case, first[0], 1, he)
    sample()
    record_stained(**actor, slides=[slide.pk])
    sample()
    record_checked(**actor, slides=[slide.pk])
    sample()
    reject(supervisor, case, slide, replace=True)
    sample()
    replacement = cut_again(**actor, slide_id=slide.pk, first=2, stain=he.pk)
    sample()
    record_stained(**actor, slides=[replacement.pk])
    sample()
    record_checked(**actor, slides=[replacement.pk])
    sample()
    preparation = prepare_from_part(
        **actor, part_id=parts[1].pk, first=1, kind="touch", count=1, stain=he.pk
    )[0]
    sample()
    reject(supervisor, case, preparation)
    sample()
    assert status_of(supervisor, case) == "ready_for_review"
    hold = send_back(**actor, seen_handoffs=0, seen_work=readings[-1], reason="Example.")
    assert histology_work(case.pk) == readings[-1] and handoffs(case.pk) == 1
    mark_ready_again(**actor, send_back_id=hold.pk)
    assert histology_work(case.pk) == readings[-1] and handoffs(case.pk) == 2


def test_another_cases_change_and_rolled_back_work_do_not_block_a_fresh_form(
    client,
    pathologist,
    supervisor,
    case,
    ready,
    demo_case,
    parts,
):
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    original = rendered_inputs(client.get(address).content.decode())
    old = histology_work(case.pk)
    other = Grossing.objects.filter(part__case=demo_case).first()
    correct(supervisor, other, "Example in another case.")
    gross = Grossing.objects.get(part=parts[0])
    with transaction.atomic():
        correct(supervisor, gross, "Rolled back example.")
        assert histology_work(case.pk) > old
        transaction.set_rollback(True)
    assert histology_work(case.pk) == old == int(original["seen_work"])
    assert client.post(address, {**original, "reason": "Review the example."}).status_code == 302
    assert SendBack.objects.filter(case=case).count() == 1


def test_previous_send_back_form_missing_only_work_claim_recovers_after_one_review(
    client,
    pathologist,
    case,
    ready,
):
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    original = rendered_inputs(client.get(address).content.decode())
    old = {k: v for k, v in original.items() if k != "seen_work"}
    old["reason"] = "Check this example."
    for _ in range(2):
        refused = client.post(address, old)
        assert refused.status_code == 200 and "out of date" in refused.content.decode().lower()
        assert refused.context["form"]["reason"].value() == old["reason"]
        assert not SendBack.objects.filter(case=case).exists()
    refreshed = rendered_inputs(refused.content.decode())
    assert int(refreshed["seen_work"]) == histology_work(case.pk)
    assert client.post(address, {**refreshed, "reason": old["reason"]}).status_code == 302


@pytest.mark.parametrize("committed", [True, False])
def test_send_back_compares_the_claim_after_a_colleagues_correction_commits_or_rolls_back(
    case,
    ready,
    pathologist,
    supervisor,
    parts,
    committed,
):
    gross = Grossing.objects.get(part=parts[0])
    claimed = histology_work(case.pk)
    reviewer_pid = Queue()

    def review():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                reviewer_pid.put(cursor.fetchone()[0])
            try:
                send_back(
                    actor=pathologist,
                    case_id=case.pk,
                    reason="Example decision.",
                    seen_handoffs=0,
                    seen_work=claimed,
                )
            except ValidationError as exc:
                return exc
            return None
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            correct(supervisor, gross, "Correction underway.")
            pending = pool.submit(review)
            pid = reviewer_pid.get(timeout=10)
            deadline = monotonic() + 10
            with connection.cursor() as cursor:
                while monotonic() < deadline:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
                    if cursor.fetchone()[0]:
                        break
                    sleep(0.02)
                else:
                    pytest.fail("Reviewer never waited on the correction transaction")
            if not committed:
                transaction.set_rollback(True)
        refusal = pending.result(timeout=10)
    if committed:
        assert refusal is not None and "grossing" in str(refusal)
        assert not SendBack.objects.filter(case=case).exists()
        assert not AuditEvent.objects.filter(action="case.sent_back").exists()
        send_back(
            actor=pathologist,
            case_id=case.pk,
            reason="Reviewed the correction.",
            seen_handoffs=0,
            seen_work=histology_work(case.pk),
        )
    else:
        assert refusal is None
    assert SendBack.objects.filter(case=case).count() == 1
