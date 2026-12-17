"""Patient links follow what the original reading saw, including during a move."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.db import connections
from django.urls import reverse
from django.utils import timezone

from access_review import activity, selectors
from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases.models import Case, CaseCorrection
from cases.services import accession_case
from core import access
from core.models import AccessKind, AccessRecord, AuditEvent
from emergency import services as emergency
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient

from .test_activity import DEFAULT, read

pytestmark = pytest.mark.django_db


def by_patient(reader, patient):
    scope = DEFAULT | {"patient": patient.pk}
    rows = selectors.selection(reader, scope)["rows"]
    assert len(rows) == activity.count(reader, scope)
    return {(row["source"], row["id"]): row for row in rows}


def test_move_in_both_reports_and_ambiguous_reads_in_neither(
    supervisor, reader, a_case, patient, other_patient
):
    case = Case(pk=a_case.pk)
    before = read(reader, case, occurred_at=timezone.now() - timedelta(minutes=1))
    move(supervisor, case.pk, other_patient)
    change = AuditEvent.objects.get(action="case.moved")
    moved = CaseCorrection.objects.get(case_id=case.pk)
    tied = read(reader, case, occurred_at=moved.recorded_at)
    uncertain = read(reader, case)
    original = read(reader, case, patient_at_read_id=patient.pk)
    after = read(reader, case, patient_at_read_id=other_patient.pk)
    old = by_patient(reader, patient)
    new = by_patient(reader, other_patient)
    key = ("change", str(change.pk))
    assert old[key] == new[key]
    assert old[key]["previous"]["pk"] == patient.pk
    assert old[key]["patient"]["pk"] == other_patient.pk
    assert old[("read", str(before.pk))]["inferred"]
    assert not old[("read", str(original.pk))]["inferred"]
    assert not new[("read", str(after.pk))]["inferred"]
    assert ("read", str(original.pk)) not in new
    assert ("read", str(after.pk)) not in old
    all_rows = selectors.selection(reader, DEFAULT | {"source": "read"})["rows"]
    for item in (tied, uncertain):
        assert ("read", str(item.pk)) not in old | new
        row = next(row for row in all_rows if row["id"] == str(item.pk))
        assert row["case_number"] == a_case.number and row["patient"] is None


@pytest.mark.django_db(transaction=True)
def test_move_before_the_answer_write_does_not_reassign_what_was_read(
    client, reader, supervisor, patient, a_case, other_patient, monkeypatch
):
    original = access.write

    def on_another_connection():
        try:
            move(supervisor, a_case.pk, other_patient)
        finally:
            connections.close_all()

    def after_move(request, records):
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(on_another_connection).result(timeout=15)
        return original(request, records)

    monkeypatch.setattr(access, "write", after_move)
    client.force_login(supervisor)
    page = client.get(reverse("cases:detail", args=[a_case.pk]))
    assert page.status_code == 200 and patient.number in page.content.decode()
    assert Case.objects.get(pk=a_case.pk).patient_id == other_patient.pk
    note = AccessRecord.objects.get(kind="record", object_type="cases.case")
    assert note.patient_at_read_id == patient.pk
    assert note.occurred_at >= CaseCorrection.objects.get(case_id=a_case.pk).recorded_at
    assert ("read", str(note.pk)) in by_patient(reader, patient)
    assert ("read", str(note.pk)) not in by_patient(reader, other_patient)


def test_start_and_file_download_keep_the_same_patient_after_a_move(
    client,
    reader,
    accessioner,
    accession_args,
    supervisor,
    user_with_emergency,
    patient,
    other_patient,
    lab_settings,
):
    case = accession_case(
        actor=accessioner,
        files=[inspect_bytes("synthetic-private-name.txt", b"synthetic private bytes")],
        **accession_args(),
    )
    use = emergency.start(
        actor=user_with_emergency,
        case_id=case.pk,
        reason=lab_settings.reasons[0],
        explanation="The shift supervisor asked for a check.",
        settings_revision=1,
    )
    assert use.patient_at_start_id == patient.pk
    file = Attachment.objects.get()
    legacy = read(
        supervisor, file, kind=AccessKind.FILE, occurred_at=timezone.now() - timedelta(minutes=1)
    )
    client.force_login(user_with_emergency)
    response = client.get(reverse("attachments:download", args=[file.pk]))
    assert response.status_code == 200
    note = AccessRecord.objects.get(emergency_use_id=use.pk)
    assert note.patient_at_read_id == patient.pk
    move(supervisor, case.pk, other_patient)
    old = by_patient(reader, patient)
    new = by_patient(reader, other_patient)
    for key in [("read", str(legacy.pk)), ("emergency", str(use.pk)), ("read", str(note.pk))]:
        assert key in old and key not in new
        assert old[key]["case_number"] == case.number
    assert old[("emergency", str(use.pk))]["emergency"]["reads"] == 1
    assert use.explanation not in str(old) and use.reason not in str(old)
    assert file.original_name not in str(old) and file.sha256 not in str(old)
    assert "synthetic private bytes" not in str(old)


def test_read_queries_are_bounded_even_across_many_distinct_people(
    reader, patient, django_assert_max_num_queries
):
    AccessRecord.objects.bulk_create(
        [
            AccessRecord(
                account_id=20001 + i,
                capacity="client",
                kind="record",
                object_type="patients.patient",
                object_id=str(patient.pk),
            )
            for i in range(112)
        ]
    )
    scope = DEFAULT | {"source": "read", "patient": patient.pk, "per_page": 100}
    with django_assert_max_num_queries(10):
        assert len(selectors.selection(reader, scope)["rows"]) == 100


def test_a_legacy_emergency_end_follows_its_start_across_a_case_move(
    reader, supervisor, a_case, make_use, user_with_emergency, patient, other_patient
):
    use = make_use(user_with_emergency, a_case)
    move(supervisor, a_case.pk, other_patient)
    event = AuditEvent.objects.get(action=emergency.ENDED)
    key = ("change", str(event.pk))
    old = by_patient(reader, patient)
    assert old[key]["person_id"] == supervisor.pk
    assert old[key]["use"] == use.number and old[key]["inferred"]
    assert key not in by_patient(reader, other_patient)
