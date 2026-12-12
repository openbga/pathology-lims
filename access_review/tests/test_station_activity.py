"""A scan concerns one selected case. A displayed mismatch can also read another case."""

import pytest
from django.core.exceptions import PermissionDenied

from access_review import activity, selectors, services
from access_review.models import Finding
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core.models import AccessKind, AccessRecord, AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from reports.tests.conftest import sign
from stations import views
from stations.models import Inventory, Scan
from stations.selectors import lookup_token
from stations.services import SCANNED, STARTED, lookup
from stations.tests.conftest import *  # noqa: F403 - case, material and sign-out fixtures
from stations.tests.helpers import scan, start, target
from stations.tests.test_pages import content, submit
from stations.tests.test_pages import url as station_url

from .test_activity import DEFAULT, read
from .test_merges import entries, event_key
from .test_pages import main, url
from .test_signing import form_for

pytestmark = pytest.mark.django_db


def test_mismatch_notes_both_original_patients_but_changes_only_the_selected_case(
    client,
    reader,
    supervisor,
    case,
    material,
    another_case,
    patient,
    other_patient,
    user_with_emergency,
    make_use,
    monkeypatch,
):
    move(supervisor, another_case.pk, other_patient)
    actor = user_with_emergency
    use = make_use(actor, case, patient_at_start_id=patient.pk)
    client.force_login(actor)
    path = station_url(case, "staining", material.direct)
    page = client.get(path)
    first = AccessRecord.objects.get(request_ref=page["X-Request-ID"])
    assert first.patient_at_read_id == patient.pk and first.emergency_use_id is None
    display = views._display

    def move_after_render(*args, **kwargs):
        # The view's closure check will see new patients before it notes either read.
        response = display(*args, **kwargs)
        move(supervisor, case.pk, other_patient)
        move(supervisor, another_case.pk, patient)
        return response

    monkeypatch.setattr(views, "_display", move_after_render)
    partner = another_case.parts.get().label
    response = submit(client, path, page, partner)
    assert "Mismatch" in content(response) and partner in content(response)
    assert "no-store" in response["Cache-Control"]
    request_ref = response["X-Request-ID"]
    notes = list(AccessRecord.objects.filter(request_ref=request_ref))
    assert len(notes) == 2
    assert {(note.object_id, note.patient_at_read_id) for note in notes} == {
        (str(case.pk), patient.pk),
        (str(another_case.pk), other_patient.pk),
    }
    for note in notes:
        assert note.account_id == actor.pk and note.kind == AccessKind.RECORD
        assert note.object_type == "cases.case" and note.emergency_use_id is None
    result = Scan.objects.get()
    assert result.case_id == case.pk and result.scanned_case_id == another_case.pk
    event = event_key(SCANNED, result)
    for owner, selected in ((patient, case), (other_patient, another_case)):
        report = entries(reader, patient=owner.pk, person=actor.pk)
        visible = {key: row for key, row in report.items() if row["request_ref"] == request_ref}
        assert (event in visible) is (selected == case)
        assert {key for key in visible if key[0] == "read"} == {
            ("read", str(note.pk)) for note in notes if note.patient_at_read_id == owner.pk
        }
        for row in visible.values():
            assert row["case_number"] == selected.number and row["patient"]["pk"] == owner.pk
            assert not row["use"] and row["inferred"] == (row["source"] == "change")
        for private in (patient.family_name, other_patient.family_name, partner, use.explanation):
            assert private not in str(report)


def test_inventory_and_scans_follow_case_history_across_a_move_and_merge(
    reader, supervisor, case, material, patient, other_patient, duplicate
):
    scope = target(case, "assembly")
    expected = {}
    for owner in (patient, other_patient, duplicate):
        if owner == other_patient:
            move(supervisor, case.pk, other_patient)
        elif owner == duplicate:
            merge(supervisor, duplicate, other_patient)
        inventory = Inventory.objects.get(pk=start(supervisor, case))
        assert scan(supervisor, scope, f"{case.number}-A-1").outcome == "matched"
        expected[owner.pk] = {
            event_key(STARTED, inventory),
            event_key(SCANNED, Scan.objects.get(inventory=inventory)),
        }
    for owner, keys in expected.items():
        for record_type in ("stations.scan", "stations.inventory"):
            report = entries(reader, source="change", patient=owner, record_type=record_type)
            assert len(report) == 1 and report.keys() <= keys
            (row,) = report.values()
            assert row["case_id"] == case.pk and row["patient"]["pk"] == owner
            assert row["person_id"] == supervisor.pk and row["inferred"]
            assert row["case_number"] == case.number


def test_lookup_after_signing_and_unknown_or_ambiguous_links(
    reader, supervisor, patient, other_patient, drafted, another_case, signer, renderer
):
    moved = move(supervisor, another_case.pk, other_patient)
    sign(signer, drafted)
    for code in (drafted.number, another_case.number, "Unrecognized input"):
        lookup(actor=supervisor, token=lookup_token(supervisor), identifier=code)
    closed = event_key(SCANNED, Scan.objects.get(case_id=drafted.pk))
    unassigned = event_key(SCANNED, Scan.objects.get(case_id=None))
    found = Scan.objects.get(case_id=another_case.pk)
    current = event_key(SCANNED, found)
    # A failed check still belongs to the selected work, unlike a general lookup miss.
    scope = target(another_case, "grossing", another_case.parts.get())
    assert scan(supervisor, scope, "Unrecognized input").outcome == "unknown"
    missed = event_key(SCANNED, Scan.objects.get(station="grossing"))
    # A legacy event exactly at the move cannot be attributed. Even misleading audit
    # details must not override the selected case on the immutable scan.
    tied = AuditEvent.objects.create(
        actor=supervisor,
        occurred_at=moved.recorded_at,
        object_type="stations.scan",
        object_id=str(found.pk),
        action="stations.synthetic",
        after={"case": drafted.pk, "patient": patient.pk, "identifier": "Synthetic text"},
    )
    legacy = read(supervisor, found)
    ambiguous = {("change", str(tied.pk)), ("read", str(legacy.pk))}
    report = entries(reader, record_type="stations.scan")
    assert report[unassigned]["case_id"] is None and report[unassigned]["patient"] is None
    for key in ambiguous:
        assert report[key]["case_id"] == another_case.pk and report[key]["patient"] is None
    assert "Synthetic text" not in str(report) and "Unrecognized input" not in str(report)
    assert entries(reader, patient=patient.pk, record_type="stations.scan").keys() == {closed}
    assert entries(reader, patient=other_patient.pk, record_type="stations.scan").keys() == {
        current,
        missed,
    }


@pytest.mark.confirmation
def test_station_review_requires_its_own_permission_and_rechecks_when_signing(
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
    start(supervisor, case)
    filters = {"record_type": "stations.inventory", "patient": patient.pk}
    portal = make_user("portal-station", "supervisor", client=clinic)
    portal.user_permissions.add(review_grant)
    for denied in (portal, supervisor):
        with pytest.raises(PermissionDenied):
            activity.count(denied, DEFAULT | filters)
        with pytest.raises(PermissionDenied):
            selectors.selection(denied, DEFAULT | filters)
        client.force_login(denied)
        assert client.get(url("workspace"), filters).status_code == 403
    client.force_login(reader)
    path = url("patient", patient.pk) + "?record_type=stations.inventory"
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
