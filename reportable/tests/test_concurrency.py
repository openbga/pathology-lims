"""An outcome and a signature of the same case at the same time: whichever comes first, the other
waits for it and then sees it. And the database rules can be unapplied only while nothing is
queued. Synthetic data."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from cases.days import laboratory_date
from reportable import queue, services
from reportable.models import QueuedReport, Status
from reports.models import ReportVersion
from reports.tests.addenda import addendum
from reports.tests.amendments import amendment
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

pytestmark = pytest.mark.django_db(transaction=True)


def statuses():
    return list(QueuedReport.objects.order_by("pk").values_list("status", flat=True))


def report(worker, entry):
    return partial(
        services.record_reported,
        actor=worker,
        entry_id=entry.pk,
        reported_on=laboratory_date(entry.version.signed_at),
        method="Registry website",
    )


@pytest.mark.parametrize("sign_later", [amendment, partial(addendum, text="Levels agree.")])
def test_a_signature_waits_for_an_outcome_and_queues_after_it(
    entry, worker, signer, drafted, sign_later
):
    signature = partial(sign_later, signer, drafted, ReportVersion.objects.get())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            report(worker, entry)()
            pid, waiting = submit(pool, signature)
            wait_for_block(pid, backend_pid(), waiting)
        waiting.result(timeout=WAIT)
    assert statuses() == [Status.REPORTED, Status.WAITING]


@pytest.mark.parametrize("taken_back", [False, True])
def test_an_outcome_waits_for_a_signature_and_is_refused(
    entry, worker, signer, drafted, monkeypatch, taken_back
):
    act = report(worker, entry)
    if taken_back:
        act()
        act = partial(
            services.return_to_queue, actor=worker, entry_id=entry.pk, reason="Wrong case"
        )
    real, started = queue.record_version, []

    with ThreadPoolExecutor(max_workers=1) as pool:

        def held(*args, **kwargs):
            real(*args, **kwargs)
            pid, waiting = submit(pool, act)
            wait_for_block(pid, backend_pid(), waiting)
            started.append(waiting)

        monkeypatch.setattr(queue, "record_version", held)
        amendment(signer, drafted, ReportVersion.objects.get())
        with pytest.raises(ValidationError) as refused:
            started[0].result(timeout=WAIT)
    expected = services.LATER_REPORT if taken_back else services.NOT_WAITING
    assert refused.value.messages == [expected]
    assert statuses() == [Status.REPORTED if taken_back else Status.REPLACED, Status.WAITING]


def test_a_replaced_entry_is_never_reopened(entry, signer, drafted):
    amendment(signer, drafted, ReportVersion.objects.get())
    with pytest.raises(DatabaseError), transaction.atomic():
        QueuedReport.objects.filter(pk=entry.pk).update(status=Status.WAITING)


def migrate(name):
    executor = MigrationExecutor(connection)
    executor.migrate([("reportable", name)])


def test_the_database_rules_are_unapplied_only_while_nothing_is_queued(entry):
    with pytest.raises(DatabaseError, match="Refusing to unapply reportable.0002"):
        migrate("0001_initial")
    assert statuses() == [Status.WAITING]


def test_the_database_rules_are_unapplied_and_applied_again(tumors):
    try:
        migrate("0001_initial")
    finally:
        migrate("0002_database_rules")
