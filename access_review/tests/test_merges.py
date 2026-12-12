"""Keep each read on the number it saw, across any later identifier and case transfers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import DatabaseError, connections
from django.urls import reverse
from django.utils import timezone

from access_review import activity, selectors, services
from access_review.models import Finding
from cases.models import Case
from cases.tests.test_patient_merge_pages import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core import access
from core.models import AccessKind, AccessRecord, AuditEvent
from emergency.models import EmergencyUse
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from patients import merging
from patients.models import PatientCorrection, PatientIdentifier, PatientMerge
from patients.services import add_identifier, correct_identifier, update_patient

from .test_activity import DEFAULT, read
from .test_pages import main, url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
SCOPE = DEFAULT | {"per_page": 100}
PRIVATE = "Synthetic issuer label"
SECRET = "EXAMPLE-ONLY-918"


def entries(reader, **filters):
    scope = SCOPE | filters
    shown = selectors.selection(reader, scope)["rows"]
    index = {(row["source"], row["id"]): row for row in shown}
    assert len(index) == len(shown) == activity.count(reader, scope)
    return index


def event_key(action, target, **filters):
    event = AuditEvent.objects.get(
        action=action, object_type=target._meta.label_lower, object_id=str(target.pk), **filters
    )
    return "change", str(event.pk)


def reveal_identifier(client, identifier):
    result = client.post(reverse("patients:identifier-reveal", args=[identifier.pk]))
    assert result.status_code == 200
    note = AccessRecord.objects.get(request_ref=result["X-Request-ID"])
    return "read", str(note.pk)


def test_repeated_transfers_keep_corrections_and_actual_reads_with_each_owner(
    client, supervisor, reader, patient, duplicate, other_patient, mrn, a_case
):
    # The first identifier moves twice. Its correction and replacement are made under
    # the intermediate record. A later move carries both, including the inactive one.
    first, middle, last = patient, duplicate, other_patient
    add_identifier(actor=supervisor, patient_id=first.pk, scheme=mrn, issuer=PRIVATE, value=SECRET)
    original = PatientIdentifier.objects.get()
    created = event_key("patient_identifier.added", original)
    client.force_login(supervisor)
    first_read = reveal_identifier(client, original)
    older = read(reader, original, occurred_at=timezone.now() - timedelta(minutes=5))
    update_patient(
        actor=supervisor,
        patient_id=first.pk,
        expected_revision=first.revision,
        reason="Checked spelling with the synthetic record.",
        family_name="Zzcorrected",
    )
    correction = PatientCorrection.objects.get()
    first_merge = merge(supervisor, middle, first)
    case_move = event_key("case.moved", Case(pk=a_case.pk), after__merge=first_merge.pk)
    move_a = event_key(merging.IDENTIFIER_MERGED, original, after__merge=first_merge.pk)
    tied = read(
        reader, original, occurred_at=PatientMerge.objects.get(pk=first_merge.pk).recorded_at
    )
    middle_read = reveal_identifier(client, original)
    uncertain = read(reader, original)
    original.refresh_from_db()
    correct_identifier(
        actor=supervisor,
        identifier_id=original.pk,
        expected_revision=original.revision,
        value="EXAMPLE-NEW-919",
        issuer=PRIVATE,
        reason="The issuer corrected the number.",
    )
    replacement = PatientIdentifier.objects.get(is_active=True)
    corrected = event_key("patient_identifier.corrected", original)
    added = event_key("patient_identifier.added", replacement)
    replaced_read = reveal_identifier(client, replacement)
    second_merge = merge(supervisor, last, middle)
    move_b = event_key(merging.IDENTIFIER_MERGED, original, after__merge=second_merge.pk)
    new_read = reveal_identifier(client, original)
    latest = client.post(reverse("patients:correction-reveal", args=[correction.pk, "name"]))
    assert latest.status_code == 200
    note = AccessRecord.objects.get(request_ref=latest["X-Request-ID"])
    assert note.patient_at_read_id == first.pk
    records = [entries(reader, patient=item.pk) for item in (first, middle, last)]
    start, between, finish = records
    assert all(
        key in start and key not in between | finish
        for key in (first_read, created, ("read", str(note.pk)), ("read", str(older.pk)))
    )
    assert start[("read", str(older.pk))]["inferred"]
    assert all(
        key in between and key not in start | finish
        for key in (middle_read, corrected, added, replaced_read)
    )
    assert new_read in finish and new_read not in start | between
    for key in (move_a, case_move):
        assert start[key] == between[key] and key not in finish
        assert start[key]["previous"]["number"] == first.number
        assert start[key]["patient"]["number"] == middle.number
    assert between[move_b] == finish[move_b] and move_b not in start
    assert between[move_b]["previous"]["number"] == middle.number
    assert between[move_b]["patient"]["number"] == last.number
    for record, expected in zip(records, (first, middle, last), strict=True):
        assert all(
            row["patient"]["pk"] == expected.pk
            for row in record.values()
            if row["source"] == "read"
        )
    all_entries = entries(reader)
    for legacy in (tied, uncertain):
        key = ("read", str(legacy.pk))
        assert key not in start | between | finish and all_entries[key]["patient"] is None
    for secret in (SECRET, PRIVATE, "EXAMPLE-NEW-919", first.family_name, "Zzcorrected"):
        assert secret not in str(all_entries)
    assert event_key(merging.MERGED_INTO, first) in start
    assert event_key(merging.MERGED_HERE, middle) in between
    assert event_key(merging.MERGED_INTO, middle) in between
    assert event_key(merging.MERGED_HERE, last) in finish


def test_a_duplicate_retired_in_place_never_moves_with_the_kept_copy(
    client, reader, supervisor, patient, duplicate, other_patient, mrn
):
    source = PatientIdentifier.objects.create(patient=duplicate, scheme=mrn, value=SECRET)
    kept = PatientIdentifier.objects.create(patient=patient, scheme=mrn, value=SECRET)
    merge(supervisor, patient, duplicate)
    merge(supervisor, other_patient, patient)
    source.refresh_from_db()
    kept.refresh_from_db()
    assert not source.is_active and source.patient_id == duplicate.pk
    assert kept.is_active and kept.patient_id == other_patient.pk
    prior = read(reader, source)
    key = event_key(merging.IDENTIFIER_RETIRED, source)
    before = entries(reader, patient=duplicate.pk)
    assert before[key] == entries(reader, patient=patient.pk)[key]
    assert before[key]["patient"]["pk"] == duplicate.pk
    assert before[key]["previous"] is None and before[key]["also_held"]["pk"] == patient.pk
    assert key not in entries(reader, patient=other_patient.pk)
    assert ("read", str(prior.pk)) in before
    client.force_login(reader)
    address, data, facts = form_for(client, url("patient", duplicate.pk) + "?source=change")
    assert client.post(address, data).status_code == 302
    saved = Finding.objects.get()
    assert selectors.signed_facts(reader, saved)["rows"] == facts["rows"]
    signed = client.get(url("finding", saved.pk))
    assert b"Already held on" in main(signed) and SECRET.encode() not in signed.content


def test_unresolved_legacy_transfers_cannot_reassign_an_older_read(
    supervisor, reader, patient, duplicate, mrn
):
    item = PatientIdentifier.objects.create(patient=patient, scheme=mrn, value=SECRET)
    prior = read(reader, item, occurred_at=timezone.now() - timedelta(days=1))
    malformed = AuditEvent.objects.create(
        actor=supervisor,
        action=merging.IDENTIFIER_MERGED,
        object_type="patients.patientidentifier",
        object_id=str(item.pk),
        before={},
        after={"merge": str(2**63), "patient": duplicate.pk},
    )
    scope = {"record_type": "patients.patientidentifier"}
    shown = entries(reader, **scope)
    assert shown[("read", str(prior.pk))]["patient"] is None
    assert shown[("change", str(malformed.pk))]["patient"] is None
    for record in (patient, duplicate):
        assert not entries(reader, patient=record.pk, **scope)


def test_specific_patient_reports_link_the_whole_chain_without_combining_histories(
    client, reader, supervisor, patient, duplicate, other_patient, make_user
):
    read(supervisor, duplicate)
    merge(supervisor, patient, duplicate)
    merge(supervisor, other_patient, patient)
    client.force_login(reader)
    for target in (patient, duplicate, other_patient):
        response = client.get(url("patient", target.pk), {"kind": "record"})
        assert response.status_code == 200
        links = response.context["related"]
        assert {item["patient"].pk for item in links} == {
            patient.pk,
            duplicate.pk,
            other_patient.pk,
        } - {target.pk}
        assert len(links) == 2
        for linked in links:
            record = linked["patient"]
            assert linked["kept"] == (record.pk == other_patient.pk)
            assert url("patient", record.pk).encode() in main(response)
            assert record.number.encode() in main(response)
        for person in (patient, duplicate, other_patient):
            assert person.family_name.encode() not in response.content
        assert len(response.context["page_obj"]) == int(target.pk == duplicate.pk)
    with pytest.raises(PermissionDenied):
        selectors.related_reports(make_user("no-grant", "admin"), patient)


def test_protected_duplicate_reads_stay_with_the_number_each_match_showed(
    client, reader, supervisor, patient, duplicate, mrn
):
    for record in (patient, duplicate):
        PatientIdentifier.objects.create(patient=record, scheme=mrn, value=SECRET)
    client.force_login(reader)
    assert client.get(reverse("patients:duplicates")).status_code == 403
    assert not AccessRecord.objects.exists()
    client.force_login(supervisor)
    response = client.get(reverse("patients:duplicates"))
    assert response.status_code == 200
    merge(supervisor, patient, duplicate)
    notes = AccessRecord.objects.filter(request_ref=response["X-Request-ID"])
    assert notes.count() == 4
    for record in (patient, duplicate):
        selected = entries(reader, patient=record.pk, source="read")
        assert len(selected) == 2
        for kind in (AccessKind.FOUND, AccessKind.REVEALED):
            note = notes.get(kind=kind, object_id=str(record.pk))
            assert note.patient_at_read_id == record.pk
            row = selected[("read", str(note.pk))]
            assert row["patient"]["number"] == record.number and row["person_id"] == supervisor.pk
        assert SECRET not in str(selected) and record.family_name not in str(selected)


@pytest.mark.django_db(transaction=True)
def test_identifier_moved_between_drawing_and_writing_keeps_the_original_read(
    client, reader, supervisor, patient, duplicate, mrn, monkeypatch
):
    item = PatientIdentifier.objects.create(patient=duplicate, scheme=mrn, value=SECRET)
    original = access.write

    def move_elsewhere():
        try:
            merge(supervisor, patient, duplicate)
        finally:
            connections.close_all()

    def after_move(request, records):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(move_elsewhere).result(timeout=20)
        return original(request, records)

    client.force_login(supervisor)
    monkeypatch.setattr(access, "write", after_move)
    key = reveal_identifier(client, item)
    item.refresh_from_db()
    assert item.patient_id == patient.pk
    note = AccessRecord.objects.get(pk=key[1])
    assert (
        note.patient_at_read_id == duplicate.pk
        and note.occurred_at >= PatientMerge.objects.get().recorded_at
    )
    assert key in entries(reader, patient=duplicate.pk) and key not in entries(
        reader, patient=patient.pk
    )


def test_an_inferred_patient_link_changed_by_a_transfer_needs_fresh_evidence(
    client, reader, supervisor, patient, duplicate, mrn
):
    item = PatientIdentifier.objects.create(patient=duplicate, scheme=mrn, value=SECRET)
    read(supervisor, item, occurred_at=timezone.now() - timedelta(minutes=1))
    client.force_login(reader)
    path, data, shown = form_for(client, url("patient", duplicate.pk) + "?source=read")
    assert not shown["rows"][0]["inferred"]
    merge(supervisor, patient, duplicate)
    response = client.post(path, data)
    assert services.STALE.encode() in main(response)
    assert b"From identifier history" in main(response)
    assert not Finding.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_rollback_to_the_merge_migration_cannot_erase_an_emergency_patient(
    user_with_emergency, a_case, make_use, patient
):
    use = make_use(user_with_emergency, a_case, patient_at_start_id=patient.pk)
    try:
        with pytest.raises(DatabaseError, match="0005_patient_at_start stays applied"):
            call_command("migrate", "emergency", "0004", interactive=False, verbosity=0)
    finally:
        call_command("migrate", interactive=False, verbosity=0)
    assert EmergencyUse.objects.get(pk=use.pk).patient_at_start_id == patient.pk
