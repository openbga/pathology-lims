"""A read an assistant made as a person is marked with the assistant in the workspace, and the
mark is kept by the database for staff reads only. Synthetic records only."""

from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from access_review import selectors
from assistants.models import Connection
from cases.models import Case
from core.access import record_assistant_read
from core.models import AccessCapacity, AccessKind, AccessRecord

pytestmark = pytest.mark.django_db
DEFAULT = {"page": 1, "per_page": 25, "sort": "-time", "report": "workspace", "source": "read"}


@pytest.fixture
def through(supervisor):  # noqa: F405 - the cases app's accounts
    return Connection.objects.create(
        user=supervisor,
        client_id="https://assistant.example/client.json",
        client_name="Example reader",
        redirect_uri="https://assistant.example/return",
        resource="https://lab.example/mcp",
        expires_at=timezone.now() + timedelta(days=1),
    )


def test_a_read_through_an_assistant_names_it(reader, supervisor, a_case, patient, through):  # noqa: F405
    record_assistant_read(
        AccessKind.RECORD,
        target=Case(pk=a_case.pk),
        account=supervisor,
        connection_id=through.pk,
        patient_id=patient.pk,
    )
    AccessRecord.objects.create(
        account=supervisor,
        capacity=AccessCapacity.LABORATORY,
        kind=AccessKind.RECORD,
        object_type="cases.case",
        object_id=str(a_case.pk),
    )
    rows = selectors.selection(reader, DEFAULT | {"person": supervisor.pk})["rows"]
    assert sorted(row["assistant"] for row in rows) == ["", "Example reader"]
    marked = next(row for row in rows if row["assistant"])
    assert marked["case_number"] == a_case.number and marked["patient"]["pk"] == patient.pk


def test_only_a_staff_read_outside_emergency_access_carries_the_mark(
    supervisor,
    make_user,
    clinic,
    a_case,
    through,  # noqa: F405
):
    portal_account = make_user("portal-reader", client=clinic)
    with pytest.raises(ValueError):
        record_assistant_read(
            AccessKind.RECORD, target=a_case, account=portal_account, connection_id=through.pk
        )
    for fields in (
        {"capacity": AccessCapacity.CLIENT},
        {"capacity": AccessCapacity.LABORATORY, "emergency_use_id": 1},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            AccessRecord.objects.create(
                account=supervisor,
                kind=AccessKind.RECORD,
                object_type="cases.case",
                object_id=str(a_case.pk),
                assistant_connection_id=through.pk,
                **fields,
            )
