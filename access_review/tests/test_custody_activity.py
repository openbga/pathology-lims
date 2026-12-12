"""A scan checks the selected work. Its custody event follows only what was found."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace

import pytest
from django.core.exceptions import PermissionDenied

from access_review import activity, selectors
from cases.tests.test_cancellation_and_files_take_turns import other_connection
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core.concurrency import one_reading
from core.models import AccessKind, AccessRecord, AuditEvent
from custody import events, views
from custody.models import CustodyEvent
from custody.tests.helpers import location
from custody.tests.helpers import move as transfer
from custody.tests.test_ui import item_url
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from stations.models import Scan
from stations.selectors import lookup_token
from stations.services import SCANNED, lookup, verify
from stations.tests.conftest import *  # noqa: F403 - the same synthetic cases and material
from stations.tests.helpers import scan_args, target

from .test_activity import DEFAULT
from .test_merges import entries, event_key
from .test_pages import url

pytestmark = pytest.mark.django_db
CUSTODY = "custody.custodyevent"


@pytest.mark.parametrize("route", ["history", "handover", "correct"])
def test_custody_pages_keep_the_original_read_even_when_the_case_moves_before_the_note(
    client, reader, supervisor, case, material, patient, other_patient, route, monkeypatch
):
    transfer(supervisor, case, material.direct, location(supervisor))
    path = item_url(route, case, material.direct)
    client.force_login(supervisor)

    @contextmanager
    def move_after_reading():
        with one_reading():
            yield
        move(supervisor, case.pk, other_patient)

    with monkeypatch.context() as patch:
        patch.setattr(views, "one_reading", move_after_reading)
        before = client.get(path)
    after = client.get(path)
    for response, owner in [(before, patient), (after, other_patient)]:
        assert response.status_code == 200 and "no-store" in response["Cache-Control"]
        assert "patient_id" not in response.context
        for person in (patient, other_patient):
            assert person.family_name.encode() not in response.content
            assert person.number.encode() not in response.content
        note = AccessRecord.objects.get(request_ref=response["X-Request-ID"])
        assert note.kind == (AccessKind.HISTORY if route == "history" else AccessKind.RECORD)
        assert note.object_type == "cases.case" and note.object_id == str(case.pk)
        assert note.patient_at_read_id == owner.pk and note.account_id == supervisor.pk
        report = entries(reader, patient=owner.pk, person=supervisor.pk, source="read")
        assert report.keys() == {("read", str(note.pk))}
        (row,) = report.values()
        assert not row["inferred"] and row["case_number"] == case.number


def test_custody_corrections_and_matches_follow_moves_and_merges_at_event_time(
    reader, supervisor, case, material, patient, other_patient, duplicate
):
    bench = location(supervisor)
    office = location(supervisor, "OFFICE", "office")
    first = transfer(supervisor, case, material.slide, bench)
    move(supervisor, case.pk, other_patient)
    correction = transfer(
        supervisor,
        case,
        material.slide,
        office,
        correction=True,
        reason="Original place incorrect.",
    )
    assert correction.handled_at == first.handled_at
    merge(supervisor, duplicate, other_patient)
    result = verify(
        **scan_args(supervisor, target(case, "staining", material.slide), f"{case.number}-A1-1"),
        location_id=bench.pk,
    )
    assert result.outcome == "matched"
    verified = CustodyEvent.objects.get(scan__isnull=False)
    for owner, event in ((patient, first), (other_patient, correction), (duplicate, verified)):
        report = entries(reader, record_type=CUSTODY, patient=owner.pk)
        assert report.keys() == {event_key(events.RECORDED, event)}
        (row,) = report.values()
        assert row["patient"]["pk"] == owner.pk and row["inferred"]
        assert row["person_id"] == supervisor.pk and row["case_number"] == case.number
        for private in (owner.family_name, correction.reason, office.name, bench.name):
            assert private not in str(row)


def test_mismatches_follow_the_resolved_item_and_unresolved_attempts_have_no_custody_case(
    reader, supervisor, case, material, another_case, patient, other_patient
):
    move(supervisor, another_case.pk, other_patient)
    place = location(supervisor)
    scope = target(case, "embedding", material.block)
    for code, expected in [
        (another_case.parts.get().label, "mismatch"),
        (another_case.number, "mismatch"),
        ("Unrecognized input", "unknown"),
    ]:
        assert (
            verify(**scan_args(supervisor, scope, code), location_id=place.pk).outcome == expected
        )
    lookup(actor=supervisor, token=lookup_token(supervisor), identifier="Unrecognized input")
    scans = Scan.objects.select_related("custody")
    selected = entries(reader, patient=patient.pk, record_type="stations.scan")
    assert selected.keys() == {event_key(SCANNED, scan) for scan in scans.filter(case_id=case.pk)}
    assert not entries(reader, patient=patient.pk, record_type=CUSTODY)
    assert not entries(reader, patient=other_patient.pk, record_type="stations.scan")
    resolved = entries(reader, patient=other_patient.pk, record_type=CUSTODY)
    assert resolved.keys() == {
        event_key(events.RECORDED, scan.custody) for scan in scans.filter(outcome="mismatch")
    }
    assert all(row["case_number"] == another_case.number for row in resolved.values())
    unassigned = entries(reader, record_type=CUSTODY)
    for key in resolved:
        unassigned.pop(key)
    assert len(unassigned) == 2
    for row in unassigned.values():
        assert row["case_id"] is None and row["patient"] is None
    assert "Unrecognized input" not in str(unassigned)


@pytest.mark.django_db(transaction=True)
def test_lookup_observation_precedes_a_move_that_commits_before_recording(
    reader, supervisor, case, material, patient, other_patient, billing, monkeypatch
):
    sample = events.position

    def move_after_observation(*args):
        seen = sample(*args)
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(
                other_connection, lambda: move(supervisor, case.pk, other_patient)
            ).result(timeout=20)
        return seen

    monkeypatch.setattr(events, "position", move_after_observation)
    lookup(actor=billing, token=lookup_token(billing), identifier=material.part.label)
    event = CustodyEvent.objects.get()
    moved = AuditEvent.objects.get(action="case.moved")
    assert event.occurred_at < moved.occurred_at < event.recorded_at
    report = entries(reader, patient=patient.pk, person=billing.pk)
    assert report.keys() == {event_key(SCANNED, event.scan), event_key(events.RECORDED, event)}
    assert not entries(reader, patient=other_patient.pk, person=billing.pk)
    for row in report.values():
        # The review continues to display the actual change-record time.
        audit = AuditEvent.objects.get(pk=row["id"])
        assert row["at"] == selectors.instant(audit.occurred_at)
        assert row["case_number"] == case.number and row["inferred"]


def test_lookup_and_custody_exactly_at_a_move_keep_the_case_but_no_patient(
    reader, supervisor, case, material, patient, other_patient, billing, monkeypatch
):
    moved = move(supervisor, case.pk, other_patient)
    sample = events.position
    monkeypatch.setattr(
        events, "position", lambda *args: replace(sample(*args), occurred_at=moved.recorded_at)
    )
    lookup(actor=billing, token=lookup_token(billing), identifier=material.part.label)
    event = CustodyEvent.objects.get()
    assert event.occurred_at == event.scan.scanned_at == moved.recorded_at
    report = entries(reader, person=billing.pk)
    assert report.keys() == {event_key(SCANNED, event.scan), event_key(events.RECORDED, event)}
    for row in report.values():
        assert row["case_id"] == case.pk and row["patient"] is None
    for person in (patient, other_patient):
        assert not entries(reader, patient=person.pk, person=billing.pk)


def test_review_grant_required_even_for_staff_who_can_handle_material(
    client, case, material, supervisor, make_user, review_grant, clinic
):
    transfer(supervisor, case, material.block, location(supervisor))
    portal = make_user("portal-custody", "supervisor", client=clinic)
    portal.user_permissions.add(review_grant)
    filters = {"record_type": CUSTODY}
    for denied in (portal, supervisor):
        with pytest.raises(PermissionDenied):
            activity.count(denied, DEFAULT | filters)
        with pytest.raises(PermissionDenied):
            selectors.selection(denied, DEFAULT | filters)
        client.force_login(denied)
        assert client.get(url("workspace"), filters).status_code == 403
