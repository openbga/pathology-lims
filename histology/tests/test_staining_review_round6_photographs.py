"""Gross photographs participate in the reviewed case's decision until the transaction ends."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, connections, transaction

from attachments.services import withdraw_attachment
from cases.services import attach_files
from core.models import AuditEvent
from histology.checking import WORK_MOVED, histology_work, send_back
from histology.models import Grossing, SendBack
from histology.services import add_photographs
from histology.tests import test_staining_concurrency as bench
from histology.tests import test_staining_review_round2 as archived
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_services import photo
from histology.tests.test_staining_review_round2 import url

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
demo_case = archived.demo_case
pytestmark = pytest.mark.django_db(transaction=True)


def in_other_connection(pid_queue, operation):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            pid_queue.put(cursor.fetchone()[0])
        try:
            operation()
        except ValidationError as exc:
            return exc.messages
        return []
    finally:
        connections.close_all()


def wait_until_blocked(pid):
    deadline = monotonic() + 10
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid])
            if cursor.fetchone()[0]:
                return
            sleep(0.02)
    pytest.fail("The second transaction did not wait for the first transaction")


@pytest.mark.parametrize("change", ["add", "withdraw"])
@pytest.mark.parametrize("first", ["photographer", "reviewer"])
@pytest.mark.parametrize("commit", [True, False])
def test_photograph_and_send_back_share_one_commit_order(
    assistant, supervisor, pathologist, ready, parts, case, change, first, commit
):
    def add():
        return add_photographs(
            actor=assistant, case_id=case.pk, part_id=parts[0].pk, files=[photo("sample.png")]
        )[0]

    if change == "withdraw":
        initial_photo = add()

    def change_photo():
        if change == "add":
            add()
        else:
            withdraw_attachment(
                actor=supervisor, attachment_id=initial_photo.pk, reason="Synthetic correction."
            )

    original = histology_work(case.pk)

    def review():
        return send_back(
            actor=pathologist,
            case_id=case.pk,
            seen_handoffs=0,
            seen_work=original,
            reason="Review the example.",
        )

    pid = Queue()
    operations = (change_photo, review) if first == "photographer" else (review, change_photo)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            operations[0]()
            pending = pool.submit(in_other_connection, pid, operations[1])
            wait_until_blocked(pid.get(timeout=10))
            if not commit:
                transaction.set_rollback(True)
        result = pending.result(timeout=10)

    if first == "photographer" and commit:
        assert result == [WORK_MOVED]
    else:
        assert result == []
    photograph_committed = first == "reviewer" or commit
    hold_committed = commit if first == "reviewer" else not commit
    assert histology_work(case.pk) == original + int(photograph_committed)
    assert SendBack.objects.filter(case=case).count() == int(hold_committed)
    assert AuditEvent.objects.filter(action="case.sent_back").count() == int(hold_committed)


def test_photo_count_is_scoped_to_this_cases_grossing_records(
    client, pathologist, assistant, accessioner, supervisor, case, parts, ready, demo_case
):
    original = histology_work(case.pk)
    client.force_login(pathologist)
    address = url("send-back", case.pk)
    opened = rendered_inputs(client.get(address).content.decode())
    # Another grossing owner, and the case's own requisition attachment, must not stale the form.
    other = Grossing.objects.filter(part__case=demo_case).first()
    photographs = add_photographs(
        actor=assistant, case_id=demo_case.pk, part_id=other.part_id, files=[photo("other.png")]
    )
    withdraw_attachment(actor=supervisor, attachment_id=photographs[0].pk, reason="Example.")
    attach_files(actor=accessioner, case_id=case.pk, files=[photo("requisition.png")])
    assert histology_work(case.pk) == int(opened["seen_work"]) == original
    assert client.post(address, {**opened, "reason": "Check the example."}).status_code == 302

    # Add two photographs together on one grossing, then a third on another.
    photographs = add_photographs(
        actor=assistant,
        case_id=case.pk,
        part_id=parts[0].pk,
        files=[photo("first.png"), photo("second.png")],
    )
    assert histology_work(case.pk) == original + 2
    add_photographs(
        actor=assistant, case_id=case.pk, part_id=parts[1].pk, files=[photo("third.png")]
    )
    assert histology_work(case.pk) == original + 3
    for index, attachment in enumerate(photographs, start=1):
        withdraw_attachment(actor=supervisor, attachment_id=attachment.pk, reason="Example.")
        assert histology_work(case.pk) == original + 3 + index
        with pytest.raises(ValidationError):
            withdraw_attachment(actor=supervisor, attachment_id=attachment.pk, reason="Repeat.")
        assert histology_work(case.pk) == original + 3 + index
