"""Competing receipts use independent PostgreSQL connections and the real services."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import connections, transaction

from accounts.models import User
from cases.models import Case, CaseNumberCounter, Part
from cases.services import accession_case
from catalog.services import update_case_type
from core.models import AuditEvent

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("retry", [False, True])
def test_simultaneous_receipts(accessioner, accession_args, retry):
    args = accession_args()
    keys = [uuid4(), uuid4()]
    if retry:
        keys[1] = keys[0]
    start = Barrier(2)

    def submit(key):
        try:
            actor = User.objects.get(pk=accessioner.pk)
            start.wait(timeout=10)
            return accession_case(actor=actor, submission_id=key, **args).number
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        numbers = list(workers.map(submit, keys))
    expected = 1 if retry else 2
    assert len(set(numbers)) == Case.objects.count() == Part.objects.count() == expected
    assert CaseNumberCounter.objects.get().last == expected
    assert AuditEvent.objects.filter(action="case.accessioned").count() == expected


def test_case_type_prefix_waits_for_uncommitted_case(accessioner, supervisor, accession_args):
    args = accession_args()
    case_type = args["case_type"]
    started = Event()

    def change_prefix():
        try:
            actor = User.objects.get(pk=supervisor.pk)
            started.set()
            update_case_type(
                actor=actor,
                case_type_id=case_type.pk,
                expected_revision=case_type.revision,
                prefix="NEW",
                reason="Synthetic prefix change",
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction.atomic():
            case = accession_case(actor=accessioner, **args)
            change = worker.submit(change_prefix)
            assert started.wait(10)
            assert case.number.startswith("S")
        with pytest.raises(ValidationError, match="prefix"):
            change.result(timeout=10)
    case_type.refresh_from_db()
    assert case_type.prefix == "S"


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_reference_rules_require_fresh_reads(level, nongyn, clinic_site, other_clinic):
    from django.db import IntegrityError, connection

    for change in (
        lambda: type(nongyn).objects.filter(pk=nongyn.pk).update(prefix="Q"),
        lambda: type(clinic_site).objects.filter(pk=clinic_site.pk).update(client=other_clinic),
    ):
        with pytest.raises(IntegrityError, match="READ COMMITTED"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
            change()
    assert type(nongyn).objects.filter(pk=nongyn.pk).update(prefix="Q") == 1
