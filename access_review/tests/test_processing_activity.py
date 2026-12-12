"""Processing work belongs to its expected case. A whole run has no single patient."""

from contextlib import contextmanager

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from access_review import activity, selectors, services
from access_review.models import Finding
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core.concurrency import one_reading
from core.models import AccessKind, AccessRecord, AuditEvent
from custody import events
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from processing import services as runs
from processing import views
from processing.models import Attempt, Embedding, End, Member, Run
from processing.tests.conftest import *  # noqa: F403 - synthetic cases and blocks
from processing.tests.helpers import embed_args, end_args, scan, start
from processing.tests.test_run_pages import confirmed
from processing.tests.test_run_pages import url as run_url
from stations.models import Scan
from stations.services import SCANNED

from .test_activity import DEFAULT
from .test_merges import entries, event_key
from .test_pages import main, url
from .test_signing import form_for

pytestmark = pytest.mark.django_db


def assert_notes(response, actor, *owners):
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    notes = list(AccessRecord.objects.filter(request_ref=response["X-Request-ID"]))
    assert len(notes) == len(owners)
    assert {(note.object_id, note.patient_at_read_id) for note in notes} == {
        (str(case.pk), patient.pk) for case, patient in owners
    }
    for note in notes:
        assert note.kind == AccessKind.RECORD and note.object_type == "cases.case"
        assert note.account_id == actor.pk and note.emergency_use_id is None
    for _, person in owners:
        assert person.number.encode() not in response.content
        assert person.family_name.encode() not in response.content
    return {("read", str(note.pk)) for note in notes}


def test_each_shown_case_is_recorded_once_from_its_reading_but_lists_and_pickers_are_not(
    client,
    reader,
    supervisor,
    case,
    material,
    another_case,
    other_block,
    patient,
    other_patient,
    monkeypatch,
):
    move(supervisor, another_case.pk, other_patient)
    client.force_login(supervisor)
    path = run_url("start")
    lookup = reverse("lookup", args=["processing-cassettes"])
    assert_notes(client.get(path), supervisor)
    assert_notes(client.get(lookup, {"q": case.number}), supervisor)
    fields = {
        "processor": "Example processor",
        "program": "Example program",
        "block_ids": [material.block.pk, material.uncut.pk, other_block.pk],
    }
    owners = [(case, patient), (another_case, other_patient)]
    review = client.post(path, fields)
    assert_notes(review, supervisor, *owners)
    form = confirmed(review)
    assert_notes(client.post(path, form | {"action": "edit"}), supervisor, *owners)
    assert client.post(path, form).status_code == 302
    pk = Run.objects.get().pk
    assert_notes(client.get(run_url("runs")), supervisor)
    assert_notes(client.get(run_url("end", pk)), supervisor, *owners)
    embedding = run_url("embed", case.pk, material.block.pk)
    page = client.get(embedding, {"run": pk})
    assert_notes(page, supervisor, owners[0])
    assert_notes(client.post(embedding, confirmed(page)), supervisor, owners[0])

    @contextmanager
    def move_after_reading():
        with one_reading():
            yield
        move(supervisor, case.pk, other_patient)

    address = run_url("workspace", pk)
    with monkeypatch.context() as patch:
        patch.setattr(views, "one_reading", move_after_reading)
        before = client.get(address)
    before_keys = assert_notes(before, supervisor, *owners)
    after_keys = assert_notes(client.get(address), supervisor, (case, other_patient), owners[1])
    old = entries(reader, patient=patient.pk, person=supervisor.pk, source="read")
    assert len(before_keys & old.keys()) == 1 and not after_keys & old.keys()
    new = entries(reader, patient=other_patient.pk, person=supervisor.pk, source="read")
    assert after_keys <= new.keys() and len(before_keys & new.keys()) == 1
    assert not any(row["inferred"] for row in [*old.values(), *new.values()])


def test_mismatch_follows_the_displayed_item_but_the_attempt_stays_with_the_roster(
    client,
    reader,
    supervisor,
    histotechnologist,
    case,
    material,
    another_case,
    other_block,
    patient,
    other_patient,
    monkeypatch,
):
    move(supervisor, another_case.pk, other_patient)
    user = histotechnologist
    client.force_login(user)
    address = run_url("workspace", start(user, material.block))
    form = confirmed(client.get(address))
    partner = f"{another_case.number}-A{other_block.number}"
    record = runs.scan

    def move_after_scan(**kwargs):
        result = record(**kwargs)
        move(supervisor, another_case.pk, patient)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(runs, "scan", move_after_scan)
        mismatch = client.post(address, form | {"identifier": partner})
    assert partner.encode() in mismatch.content and b"Mismatch" in mismatch.content
    reads = assert_notes(mismatch, user, (case, patient), (another_case, other_patient))
    checked = Scan.objects.get()
    selected = {event_key(runs.ATTEMPTED, Attempt.objects.get()), event_key(SCANNED, checked)}
    resolved = {event_key(events.RECORDED, checked.custody)}
    for visible, owner, keys in [
        (case, patient, selected),
        (another_case, other_patient, resolved),
    ]:
        report = entries(reader, patient=owner.pk, person=user.pk)
        shown = {
            key: row
            for key, row in report.items()
            if row["request_ref"] == mismatch["X-Request-ID"]
        }
        assert {key for key in shown if key[0] == "change"} == keys
        assert len(shown.keys() & reads) == 1
        assert all(row["case_number"] == visible.number for row in shown.values())
        assert partner not in str(shown) and owner.family_name not in str(shown)

    # Loss of access between the scan and redraw must also suppress the read.
    scope = views.case_records
    monkeypatch.setattr(
        views, "case_records", lambda actor: scope(actor).exclude(pk=another_case.pk)
    )
    hidden = client.post(address, confirmed(mismatch) | {"identifier": partner})
    assert partner.encode() not in hidden.content and b"no longer available" in hidden.content
    assert_notes(hidden, user, (case, patient))
    missed = client.post(address, confirmed(hidden) | {"identifier": "Synthetic unknown"})
    assert b"Synthetic unknown" not in missed.content
    assert_notes(missed, user, (case, patient))
    assert entries(reader, patient=patient.pk, record_type="processing.attempt").keys() == {
        event_key(runs.ATTEMPTED, attempt) for attempt in Attempt.objects.all()
    }


def test_a_mismatch_already_on_the_roster_uses_its_redrawn_case_once(
    client,
    supervisor,
    histotechnologist,
    case,
    material,
    another_case,
    other_block,
    patient,
    other_patient,
    monkeypatch,
):
    user = histotechnologist
    client.force_login(user)
    address = run_url("workspace", start(user, material.block, other_block))
    first = client.get(address)
    partner = first.context["page"].rows[1].item.identifier
    record = runs.scan

    def move_before_redraw(**kwargs):
        result = record(**kwargs)
        move(supervisor, another_case.pk, other_patient)
        return result

    monkeypatch.setattr(runs, "scan", move_before_redraw)
    response = client.post(address, confirmed(first) | {"identifier": partner})
    assert response.context["result"].outcome == "mismatch"
    assert_notes(response, user, (case, patient), (another_case, other_patient))


def test_counts_scans_and_embedding_follow_the_patient_at_each_change_across_moves_and_merges(
    reader, supervisor, case, material, another_case, patient, other_patient, duplicate
):
    pk = start(supervisor, material.block, material.uncut)
    scan(supervisor, pk)
    before = Attempt.objects.get()
    moved = move(supervisor, case.pk, other_patient)
    runs.embed(**embed_args(supervisor, case, material.block))
    scan(supervisor, pk, 1)
    middle = Attempt.objects.exclude(pk=before.pk).get()
    merge(supervisor, duplicate, other_patient)
    runs.embed(**embed_args(supervisor, case, material.uncut))
    assert scan(supervisor, pk).already
    repeat = Attempt.objects.exclude(pk__in=[before.pk, middle.pk]).get()
    runs.end(**end_args(supervisor, pk))
    tied = AuditEvent.objects.create(
        actor=supervisor,
        occurred_at=moved.recorded_at,
        object_type="processing.attempt",
        object_id=str(before.pk),
        action="processing.synthetic",
        after={"case": another_case.pk, "patient": patient.pk, "note": "Private synthetic detail"},
    )
    ambiguous = entries(reader, record_type="processing.attempt")[("change", str(tied.pk))]
    assert ambiguous["case_number"] == case.number and ambiguous["patient"] is None
    assert "Private synthetic detail" not in str(ambiguous)
    for person, check, counted, embedded in (
        (patient, before, True, None),
        (other_patient, middle, True, material.block),
        (duplicate, repeat, False, material.uncut),
    ):
        expected = {
            "processing.attempt": {event_key(runs.ATTEMPTED, check)},
            "processing.member": {event_key(runs.COUNTED, Member.objects.get(attempt=check))}
            if counted
            else set(),
            "processing.embedding": {
                event_key(runs.EMBEDDED, Embedding.objects.get(block=embedded))
            }
            if embedded
            else set(),
        }
        for record_type, keys in expected.items():
            report = entries(reader, patient=person.pk, record_type=record_type)
            assert report.keys() == keys
            for row in report.values():
                assert row["case_id"] == case.pk and row["patient"]["pk"] == person.pk
                assert row["person_id"] == supervisor.pk and row["inferred"]
                assert person.family_name not in str(row)
    for action, header in ((runs.STARTED, Run.objects.get()), (runs.ENDED, End.objects.get())):
        report = entries(reader, record_type=header._meta.label_lower)
        assert report.keys() == {event_key(action, header)}
        (row,) = report.values()
        assert row["case_id"] is None and row["patient"] is None


@pytest.mark.confirmation
def test_processing_roles_and_activity_review_are_separate_and_signing_rechecks_the_move(
    client,
    reader,
    supervisor,
    case,
    material,
    patient,
    other_patient,
    make_user,
    review_grant,
    clinic,
):
    pk = start(supervisor, material.block)
    scan(supervisor, pk)
    filters = {"record_type": "processing.member", "patient": patient.pk}
    portal = make_user("portal-processing", "supervisor", client=clinic)
    portal.user_permissions.add(review_grant)
    for denied in (portal, supervisor):
        with pytest.raises(PermissionDenied):
            activity.count(denied, DEFAULT | filters)
        with pytest.raises(PermissionDenied):
            selectors.selection(denied, DEFAULT | filters)
        client.force_login(denied)
        assert client.get(url("workspace"), filters).status_code == 403
    client.force_login(reader)
    assert client.get(run_url("workspace", pk)).status_code == 403
    path = url("patient", patient.pk) + "?record_type=processing.member"
    address, stale, before = form_for(client, path)
    (row,) = before["rows"]
    assert not row["inferred"] and row["case_number"] == case.number
    move(supervisor, case.pk, other_patient)
    assert services.STALE.encode() in main(client.post(address, stale))
    assert not Finding.objects.exists()
    address, valid, fresh = form_for(client, path)
    assert fresh["rows"][0]["inferred"]
    assert client.post(address, valid).status_code == 302
    assert selectors.signed_facts(reader, Finding.objects.get())["rows"] == fresh["rows"]
