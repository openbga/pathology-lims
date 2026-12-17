"""Only the exact, unambiguous audit event can use a cytology recording's patient key."""

from datetime import timedelta

import pytest
from django.db import connection, transaction

from cases.days import laboratory_date
from core.audit import record_event
from core.models import AuditEvent
from cytology import parts, screening
from histology.tests.conftest import he as he

from .test_activity import read
from .test_cytology_activity import NOTES, PART, SCREEN, details, screen
from .test_cytology_activity import checked_direct as checked_direct
from .test_cytology_activity import cyto_case as cyto_case
from .test_cytology_activity import cyto_parts as cyto_parts
from .test_cytology_activity import screener as screener
from .test_merges import entries

pytestmark = pytest.mark.django_db


@pytest.fixture(params=[PART, SCREEN])
def writing(request, screener, cyto_case, cyto_parts):
    if request.param == SCREEN:
        request.getfixturevalue("checked_direct")

        def append():
            return screen(screener, cyto_case, notes=NOTES)

        return (
            screening,
            append,
            "ALTER TABLE cytology_screening DISABLE TRIGGER cytology_screen_audited",
        )

    def append():
        return details(screener, cyto_parts[0])

    return parts, append, "ALTER TABLE cytology_partrecord DISABLE TRIGGER cytology_part_audited"


def _reference(record):
    return {"object_type": record._meta.label_lower, "object_id": str(record.pk)}


def _key(event):
    return "change", str(event.pk)


def _copies(event):
    return {
        "actor_id": event.actor_id,
        "object_type": event.object_type,
        "object_id": event.object_id,
        "action": event.action,
        "before": event.before,
        "after": event.after,
        "reason": event.reason,
        "occurred_at": event.occurred_at,
    }


def test_forged_later_audits_and_direct_reads_cannot_take_the_link(
    reader, supervisor, screener, cyto_case, patient, writing
):
    _, append, _ = writing
    record = append()
    reference = _reference(record)
    original = AuditEvent.objects.get(**reference)
    saved = _copies(original)
    unknown = {
        _key(AuditEvent.objects.create(**(saved | different)))
        for different in (
            {},
            {"actor_id": supervisor.pk},
            {"action": "cytology.screening_voided"},
            {"object_id": "0" + saved["object_id"]},
            {"object_id": str(2**63)},
            {"object_id": "synthetic-nonnumeric-key"},
            {"after": original.after | {"patient": patient.pk}},
            {"before": {"case": cyto_case.pk}},
            {"reason": NOTES},
        )
    }
    wrong_type = AuditEvent.objects.create(
        **(saved | {"object_type": "cases.case", "object_id": str(cyto_case.pk)})
    )
    fake_read = read(screener, record, patient_at_read_id=patient.pk)
    fake_read_key = "read", str(fake_read.pk)
    scope = {"record_type": reference["object_type"]}
    assert entries(reader, **scope, patient=patient.pk).keys() == {_key(original)}
    assert not entries(reader, **scope, patient=patient.pk, source="read")
    shown = entries(reader, **scope)
    assert shown.keys() == {_key(original), fake_read_key} | unknown
    for key in unknown | {fake_read_key}:
        assert shown[key]["patient"] is None and shown[key]["case_id"] is None
    cases = entries(reader, record_type="cases.case", record=str(cyto_case.pk))
    assert cases[_key(wrong_type)]["patient"] is None and cases[_key(wrong_type)]["case_id"] is None


@pytest.mark.parametrize("exact_copy", [False, True], ids=["incomplete", "exact"])
def test_multiple_candidates_in_the_same_write_leave_all_candidates_unlinked(
    reader, patient, writing, monkeypatch, exact_copy
):
    module, append, _ = writing

    def twice(**values):
        record_event(**values)
        record_event(**(values if exact_copy else values | {"after": {"synthetic": True}}))

    monkeypatch.setattr(module, "record_event", twice)
    record = append()
    scope = {"record_type": record._meta.label_lower, "record": str(record.pk), "source": "change"}
    assert not entries(reader, **scope, patient=patient.pk)
    rows = entries(reader, **scope)
    assert len(rows) == 2
    assert all(row["patient"] is None and row["case_id"] is None for row in rows.values())


def test_after_restore_only_a_sole_exact_candidate_can_bind(reader, patient, writing, monkeypatch):
    module, append, disable_check = writing

    def separate_write(**values):
        with transaction.atomic():
            return record_event(**values)

    # Simulate restored rows with different transaction IDs. Roll back the synthetic
    # insert and trigger state together. All other tests use normal writer checks.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(disable_check)
        monkeypatch.setattr(module, "record_event", separate_write)
        record = append()
        reference = _reference(record)
        event = AuditEvent.objects.get(**reference)
        day = laboratory_date(event.occurred_at).isoformat()
        scope = {
            "record_type": reference["object_type"],
            "record": reference["object_id"],
            "source": "change",
        }
        within_day = scope | {"date_from": day, "date_to": day}
        assert entries(reader, **within_day, patient=patient.pk).keys() == {_key(event)}
        copy = AuditEvent.objects.create(
            **(
                _copies(event)
                | {
                    "after": {"synthetic": True},
                    "occurred_at": event.occurred_at - timedelta(days=2),
                }
            )
        )
        assert not entries(reader, **within_day, patient=patient.pk)
        rows = entries(reader, **scope)
        assert rows.keys() == {_key(event), _key(copy)}
        assert all(row["patient"] is None and row["case_id"] is None for row in rows.values())
        transaction.set_rollback(True)


def test_part_audit_uses_the_same_exact_json_as_the_database_guard(
    reader, patient, screener, cyto_parts, monkeypatch
):
    def changed_spelling(**values):
        # JSONB equality accepts 1.0 as 1, but the part trigger compares the text.
        return record_event(**(values | {"after": values["after"] | {"number": 1.0}}))

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("ALTER TABLE cytology_partrecord DISABLE TRIGGER cytology_part_audited")
        monkeypatch.setattr(parts, "record_event", changed_spelling)
        record = details(screener, cyto_parts[0])
        scope = {"record_type": PART, "record": str(record.pk)}
        (row,) = entries(reader, **scope).values()
        assert row["patient"] is None and row["case_id"] is None
        assert not entries(reader, **scope, patient=patient.pk)
        transaction.set_rollback(True)
