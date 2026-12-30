"""The workspace and reports share one order, filters and safe projection."""

from datetime import UTC, datetime

import pytest
from django.test import override_settings
from django.utils import timezone

from access_review import activity, selectors
from cases.models import Case
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent

pytestmark = pytest.mark.django_db
DEFAULT = {"page": 1, "per_page": 25, "sort": "-time", "report": "workspace"}


def read(reader, target, *, kind=AccessKind.RECORD, **fields):
    return AccessRecord.objects.create(
        account=reader,
        capacity=AccessCapacity.CLIENT if reader.client_id else AccessCapacity.LABORATORY,
        kind=kind,
        object_type=target._meta.label_lower,
        object_id=str(target.pk),
        **fields,
    )


def test_each_source_uses_its_own_person(reader, user_with_emergency, make_use, a_case, patient):
    use = make_use(user_with_emergency, a_case)
    read(user_with_emergency, patient, kind=AccessKind.REVEALED, emergency_use_id=use.pk)
    wrong = read(reader, patient, emergency_use_id=use.pk)
    scope = DEFAULT | {"patient": patient.pk}
    facts = selectors.selection(reader, scope)
    assert activity.count(reader, scope) == len(facts["rows"])
    by_source = {row["source"] for row in facts["rows"]}
    assert by_source == {"change", "read", "emergency"}
    linked = [row for row in facts["rows"] if row["use"] == use.number]
    assert len(linked) == 2
    assert all(row["person_id"] == user_with_emergency.pk for row in linked)
    (state,) = [row["emergency"] for row in linked if row["emergency"]]
    assert state["reads"] == 1
    assert state["outcome"] == "Awaiting review"
    assert use.explanation not in str(facts) and use.reason not in str(facts)
    assert patient.family_name not in str(facts)
    mine = selectors.selection(reader, scope | {"person": reader.pk})
    assert len(mine["rows"]) == 1 and mine["rows"][0]["id"] == str(wrong.pk)
    assert not mine["rows"][0]["use"]


def test_ties_break_by_source_then_id_and_filter_before_paging(reader, a_case, patient):
    instant = timezone.now()
    reads = [
        read(reader, Case(pk=a_case.pk), occurred_at=instant, patient_at_read_id=patient.pk)
        for _ in range(27)
    ]
    event = AuditEvent.objects.create(
        actor=reader,
        action="case.view.test",
        object_type="cases.case",
        object_id=str(a_case.pk),
        before={"name": patient.family_name},
        after={"text": "PRIVATE DRAFT"},
        reason="PRIVATE REASON",
    )
    scope = DEFAULT | {"person": reader.pk, "record_type": "cases.case", "record": str(a_case.pk)}
    first = selectors.selection(reader, scope)["rows"]
    second = selectors.selection(reader, scope | {"page": 2})["rows"]
    assert [row["id"] for row in first + second] == [
        str(event.pk),
        *(str(r.pk) for r in reversed(reads)),
    ]
    assert "PRIVATE" not in str(first) and patient.family_name not in str(first)
    assert activity.count(reader, scope | {"kind": "record"}) == len(reads)
    assert activity.count(reader, scope | {"kind": "file"}) == 0
    assert activity.count(reader, scope | {"record": str(a_case.pk + 1)}) == 0


@override_settings(TIME_ZONE="America/New_York")
def test_a_repeated_hour_and_both_day_boundaries(reader, patient):
    for day, hour in [(1, 3), (1, 4), (1, 5), (1, 6), (2, 4), (2, 5)]:
        read(reader, patient, occurred_at=datetime(2026, 11, day, hour, tzinfo=UTC))
    scope = DEFAULT | {"date_from": "2026-11-01", "date_to": "2026-11-01", "source": "read"}
    with timezone.override("Asia/Tokyo"):
        facts = selectors.selection(reader, scope)
    assert len(facts["rows"]) == 4
    assert [row["at"][-6:] for row in facts["rows"]] == ["-05:00", "-05:00", "-04:00", "-04:00"]


def test_a_case_note_uses_only_the_original_reading(
    reader, patient, a_case, rf, django_assert_num_queries
):
    from core import access

    deferred = Case.objects.only("pk").get(pk=a_case.pk)
    targets = [
        (Case(pk=a_case.pk, patient_id=patient.pk), patient.pk),
        (deferred, None),
        (Case(pk=a_case.pk), None),
        (patient, patient.pk),
    ]
    with django_assert_num_queries(0):
        for target, expected in targets:
            request = rf.get("/")
            access.note(request, AccessKind.RECORD, target=target, account=reader)
            (note,) = access.noted(request)
            assert note.patient_at_read_id == expected


def test_the_activity_queries_run_without_compilation(reader, patient):
    """PostgreSQL would compile them for longer than a request may take, whatever they return."""
    from django.db import connection

    read(reader, patient)
    seen = []

    def compiling(execute, sql, params, many, context):
        if "WITH" in sql and "core_auditevent" in sql:
            with context["connection"].connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('jit')")
                seen.append(cursor.fetchone()[0])
        return execute(sql, params, many, context)

    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL jit = on")
    for scope in (DEFAULT, DEFAULT | {"patient": patient.pk}):
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL jit = on")
        with connection.execute_wrapper(compiling):
            assert activity.count(reader, scope) and activity.rows(reader, scope)
    assert seen == ["off"] * 4
