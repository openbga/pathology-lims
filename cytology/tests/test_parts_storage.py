"""Direct PostgreSQL writes must preserve the part chain and its exact attributed audit."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from cases.tests.test_correction_services import cancel
from catalog.services import create_reason
from core.audit import record_event
from core.models import AuditEvent
from core.signoffs import name_of
from cytology import parts
from cytology.models import PartRecord
from histology.tests.helpers import accession_case
from requisitions.tests.helpers import decided, raised

from .test_parts import events, form

pytestmark = pytest.mark.django_db


def initial(actor, case, part):
    return {
        "case_id": case.pk,
        "case_revision": case.revision,
        "patient_id": case.patient_id,
        "part_id": part.pk,
        "part_revision": part.revision,
        "number": 1,
        "recorded_by_id": actor.pk,
        "recorder": name_of(actor),
        "volume": "0.200",
    }


def refused(values, **changes):
    # A missing audit would fail later. The row itself must be refused on INSERT.
    with pytest.raises(IntegrityError), transaction.atomic():
        PartRecord.objects.create(**(values | changes))


def test_database_checks_the_source_kind_actor_clock_and_exact_number(
    screener, cyto_case, cyto_parts, accessioner, accession_args, supervisor
):
    ordinary = accession_case(actor=accessioner, **accession_args())
    refused(initial(screener, ordinary, ordinary.parts.get()))
    values = initial(screener, cyto_case, cyto_parts[0])
    for fields in (
        {"case_id": ordinary.pk},
        {"part_id": ordinary.parts.get().pk},
        {"patient_id": cyto_case.patient_id + 10},
        {"case_revision": cyto_case.revision + 1},
        {"part_revision": cyto_parts[0].revision + 1},
        {"recorded_by_id": supervisor.pk, "recorder": name_of(supervisor)},
        {"recorder": "Someone else"},
        {"recorded_at": timezone.now() - timedelta(days=1)},
        {"number": 2},
        {"volume": ""},
        {"volume": "-1"},
        {"volume": "NaN"},
        {"volume": "Infinity"},
        {"volume": "1e3"},
        {"volume": "1.1234567"},
        {"volume": "1000000000000"},
        {"volume": "１２"},
        {"adequacy": "x" * 2001},
        {"adequacy": "\u00a0"},
    ):
        refused(values, **fields)
    assert not PartRecord.objects.exists() and not events().exists()


def test_direct_insert_cannot_skip_a_revision_edit_history_or_fork(screener, cyto_case, cyto_parts):
    a = parts.record_part(**form(screener, cyto_case), volume="0.2")
    b = parts.record_part(**form(screener, cyto_case, 1), volume="0.5")
    proposal = initial(screener, cyto_case, cyto_parts[0]) | {
        "number": 2,
        "previous_id": a.pk,
        "reason": "Change precision.",
    }
    for changed in (
        {"volume": "0.2"},
        {"number": 1},
        {"number": 3},
        {"previous_id": None},
        {"previous_id": b.pk},
        {"reason": ""},
        {"reason": " \t"},
    ):
        refused(proposal, **changed)
    with (
        pytest.raises(IntegrityError, match="attributed history"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        PartRecord.objects.create(**proposal)
        cursor.execute("SET CONSTRAINTS cytology_part_audited IMMEDIATE")
    current = parts.record_part(**form(screener, cyto_case), volume="0.200", reason="Precision.")
    refused(proposal, volume="3")
    rows = PartRecord.objects.filter(pk=current.pk)
    for operation in (lambda: rows.update(reason="Altered"), rows.delete):
        with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
            operation()
    assert set(PartRecord.objects.filter(successor=None)) == {b, current}
    assert events().count() == 3


def test_database_checks_rejected_and_closed_cases(
    screener, cyto_case, cyto_parts, accessioner, supervisor
):
    reason = create_reason(actor=supervisor, code="TEST", name="Review requested")
    issue = raised(accessioner, cyto_case, reason, cyto_parts[0])
    decided(accessioner, issue, "reject", reviewed_material=True)
    refused(initial(screener, cyto_case, cyto_parts[0]))
    cancel(accessioner, cyto_case)
    cyto_case.refresh_from_db()
    refused(initial(screener, cyto_case, cyto_parts[1]))


def test_an_incomplete_or_inaccurate_event_rolls_back_the_revision(
    screener, cyto_case, supervisor, monkeypatch
):
    original = parts.record_part(**form(screener, cyto_case), volume="1.00")
    data = form(screener, cyto_case)
    for change in (
        None,
        {"actor": supervisor},
        {"reason": ""},
        {"action": "cytology.part_recorded"},
        {"before": {"previous": original.pk}},
        {"after": {"volume": "1.20"}},
        {"after": {"adequacy": "Missing"}},
        {"after": {"extra": True}},
    ):

        def replace_event(*, change=change, **values):
            if change is None:
                return
            if "after" in change:
                values["after"].update(change["after"])
            else:
                values.update(change)
            return record_event(**values)

        monkeypatch.setattr(parts, "record_event", replace_event)
        with pytest.raises(IntegrityError, match="attributed history"):
            parts.record_part(**data, volume="1.2", adequacy="New wording", reason="Change.")
    assert PartRecord.objects.get() == original and events().count() == 1


def test_an_unavailable_audit_rolls_back_even_the_first_record(screener, cyto_case, monkeypatch):
    def fail(**values):
        raise RuntimeError("Unavailable")

    monkeypatch.setattr(parts, "record_event", fail)
    with pytest.raises(RuntimeError, match="Unavailable"):
        parts.record_part(**form(screener, cyto_case), volume="0")
    assert not PartRecord.objects.exists() and not events().exists()


@pytest.mark.parametrize("audit_only", [False, True])
def test_reversal_keeps_recorded_history(screener, cyto_case, audit_only):
    guard = import_module("cytology.migrations.0002_part_records").REVERSE_GUARD
    if audit_only:
        AuditEvent.objects.create(
            actor=screener,
            object_type="cytology.partrecord",
            action="cytology.part_recorded",
            object_id="1",
        )
    else:
        parts.record_part(**form(screener, cyto_case), volume="0")
    with (
        pytest.raises(DatabaseError, match="Refusing to unapply cytology.0002"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_an_older_snapshot_cannot_authorize_a_record(screener, cyto_case, cyto_parts):
    data = form(screener, cyto_case)
    values = initial(screener, cyto_case, cyto_parts[0])
    for error, writer in (
        (ValidationError, lambda: parts.record_part(**data, volume="0.2")),
        (IntegrityError, lambda: PartRecord.objects.create(**values)),
    ):
        with pytest.raises(error, match="READ COMMITTED"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            writer()
    assert not PartRecord.objects.exists() and not events().exists()
