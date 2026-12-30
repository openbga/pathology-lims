"""Consultation activity follows each receipt, result, correlation and historical read."""

from urllib.parse import urlencode

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from access_review import activity, selectors
from access_review.models import Finding
from cases.tests.test_correction_services import correct
from cases.tests.test_patient_merge_pages import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from consultations.tests.return_helpers import commit_checks
from core.models import AccessKind, AccessRecord, AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import assistant as assistant
from histology.tests.conftest import he as he
from intraoperative.models import Kind, Outcome
from intraoperative.tests.factories import conversation, correlation, receipt, result
from intraoperative.tests.test_material import corrected, voided
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.conftest import slide_case as slide_case
from signout.tests.conftest import another_case as another_case

from .test_activity import DEFAULT, read
from .test_cytology_activity_binding import _copies, _key
from .test_merges import entries, event_key
from .test_pages import main, url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
ENTRY = "intraoperative.entry"
RECEIPT = "intraoperative.receipt"
RESULT = "intraoperative.result"
CORRELATION = "intraoperative.correlation"
PRELIMINARY = "Original invented preliminary wording."
REPLACEMENT = "Corrected invented preliminary wording."
REASON = "Checked the invented history."
MESSAGE = "Private discussion of the invented consultation."


def _consultations(rows):
    return {key: row for key, row in rows.items() if row["type"].startswith("intraoperative.")}


def _opened(client, case, account, patient, *, earlier=(), voids=(), form=None):
    kind = AccessKind.RECORD if form else AccessKind.HISTORY
    path = (
        reverse("intraoperative:void", args=[case.pk, form.entry_id])
        if form
        else reverse("intraoperative:history", args=[case.pk])
    )
    page = client.get(path)
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    for item, _ in voids:
        assert b"Voided receipt" in main(page)
        assert f"Revision {item.revision} ·".encode() in main(page)
    notes = AccessRecord.objects.filter(request_ref=page["X-Request-ID"])
    assert {(note.kind, note.account_id) for note in notes} == {(kind, account.pk)}
    assert {(note.object_type, note.object_id, note.patient_at_read_id) for note in notes} == {
        ("cases.case", str(case.pk), patient.pk),
        *((ENTRY, str(item.entry_id), original.pk) for item, original in earlier),
        *((RECEIPT, str(item.pk), at_void.pk) for item, at_void in voids),
    }
    assert notes.count() == len(earlier) + len(voids) + 1
    return {(note.object_type, note.object_id): ("read", str(note.pk)) for note in notes}


def test_void_history_keeps_the_intermediate_patient_after_a_move_and_return(
    client, reader, slide_case, signer, accessioner, supervisor, other_patient, duplicate
):
    case, _ = slide_case
    original = case.patient
    initial = receipt(accessioner, case)
    call = conversation(signer, case, message=MESSAGE)
    result(signer, initial, call_id=call.pk, preliminary=PRELIMINARY)
    move(supervisor, case.pk, other_patient)
    discarded = voided(signer, initial, reason=REASON)
    commit_checks()
    assert discarded.patient_id == other_patient.pk and discarded.revision == 2

    client.force_login(signer)
    earlier = [(initial, original)]
    _opened(client, case, signer, other_patient, earlier=earlier)
    move(supervisor, case.pk, duplicate)
    voids = [(discarded, other_patient)]
    later = _opened(client, case, signer, duplicate, earlier=earlier, voids=voids)
    target = (RECEIPT, str(discarded.pk))
    scope = {"source": "read", "record_type": RECEIPT, "record": target[1], "person": signer.pk}
    assert not entries(reader, patient=original.pk, **scope)
    assert not entries(reader, patient=duplicate.pk, **scope)
    middle = entries(reader, patient=other_patient.pk, **scope)
    assert set(middle) == {later[target]}
    row = middle[later[target]]
    assert row["action"] == AccessKind.HISTORY.label and row["key"] == target[1]
    assert row["case_id"] == case.pk and row["case_number"] == case.number
    assert row["consultation_number"] == 1 and row["consultation_revision"] == 2
    assert row["patient"]["pk"] == other_patient.pk and not row["inferred"]

    client.force_login(reader)
    page = url("patient", other_patient.pk) + "?" + urlencode(scope)
    path, posted, facts = form_for(client, page)
    assert facts["rows"] == [row]
    move(supervisor, case.pk, original)
    assert client.post(path, posted).status_code == 302
    finding = Finding.objects.get()
    assert selectors.signed_facts(reader, finding)["rows"] == [row]
    detail = client.get(url("finding", finding.pk))
    assert b"Consultation 1" in main(detail) and b"revision 2" in main(detail)
    for private in (REASON, PRELIMINARY, MESSAGE, other_patient.family_name, call.recipient_name):
        assert private not in repr(facts) + finding.signature.content + detail.content.decode()

    client.force_login(signer)
    returned = _opened(client, case, signer, original, earlier=earlier, voids=voids)
    assert set(entries(reader, patient=other_patient.pk, **scope)) == {
        later[target],
        returned[target],
    }
    assert not entries(reader, patient=original.pk, **scope)


def test_revisions_and_reads_keep_their_own_route_after_a_transfer_and_merge(
    client,
    reader,
    slide_case,
    signer,
    accessioner,
    supervisor,
    clinician,
    clinic_site,
    other_patient,
    duplicate,
):
    case, slide = slide_case
    original_patient = case.patient
    initial = receipt(accessioner, case, kind=Kind.FROZEN, received_by_id=signer.pk)
    call = conversation(signer, case, message=MESSAGE)
    material = {"block_ids": [slide.block_id], "slide_ids": [slide.pk]}
    first = result(signer, initial, call_id=call.pk, preliminary=PRELIMINARY, **material)
    review = correlation(signer, first)
    updated = corrected(accessioner, initial, received_by_id=accessioner.pk, reason=REASON)
    second = result(
        signer, updated, call_id=call.pk, preliminary=REPLACEMENT, reason=REASON, **material
    )
    replacement = correlation(signer, second, outcome=Outcome.MINOR, reason=REASON)
    commit_checks()
    changes = [
        ("received", initial, "Recorded intraoperative receipt"),
        ("reported", first, "Recorded intraoperative preliminary result"),
        ("correlated", review, "Recorded intraoperative correlation"),
        ("corrected", updated, "Corrected intraoperative receipt"),
        ("report_corrected", second, "Corrected intraoperative preliminary result"),
        ("correlation_corrected", replacement, "Corrected intraoperative correlation"),
    ]
    original = _consultations(entries(reader, patient=original_patient.pk, source="change"))
    assert len(original) == len(changes)
    for action, revision, label in changes:
        row = original[event_key(f"intraoperative.{action}", revision)]
        assert row["action"] == label
        assert row["case_id"] == case.pk and row["case_number"] == case.number
        assert row["consultation_number"] == 1 and row["consultation_revision"] == revision.revision
        assert row["person_id"] == revision.recorded_by_id
        assert row["patient"]["pk"] == original_patient.pk and not row["inferred"]

    client.force_login(signer)
    before = _opened(client, case, signer, original_patient)
    correct(accessioner, case, details={"ordering_clinician": clinician.pk})
    _opened(client, case, signer, original_patient)
    correct(accessioner, case, details={"site": clinic_site.pk})
    after_order = _opened(
        client, case, signer, original_patient, earlier=[(initial, original_patient)]
    )
    move(supervisor, case.pk, other_patient)
    case.refresh_from_db()
    resolving = _opened(
        client, case, signer, other_patient, earlier=[(initial, original_patient)], form=initial
    )
    discarded = voided(signer, initial, reason=REASON)
    added = receipt(accessioner, case)
    changed = corrected(accessioner, added, received_by_id=signer.pk, reason=REASON)
    commit_checks()
    assert discarded.patient_id == other_patient.pk and discarded.revision == 3
    assert discarded.received_at == initial.received_at
    assert discarded.received_by_id == updated.received_by_id

    merge(supervisor, duplicate, other_patient)
    later = _opened(
        client,
        case,
        signer,
        duplicate,
        earlier=[(initial, original_patient), (added, other_patient)],
        voids=[(discarded, other_patient)],
    )
    old_reads = entries(reader, patient=original_patient.pk, source="read", person=signer.pk)
    target = (ENTRY, str(initial.entry_id))
    assert set(_consultations(old_reads)) == {after_order[target], resolving[target], later[target]}
    assert before[("cases.case", str(case.pk))] in old_reads
    for key in _consultations(old_reads):
        row = old_reads[key]
        assert row["case_id"] == case.pk and row["consultation_number"] == 1
        assert row["consultation_revision"] is None and not row["inferred"]
    assert _consultations(entries(reader, patient=original_patient.pk, source="change")) == original

    middle = entries(reader, patient=other_patient.pk)
    assert set(_consultations(middle)) == {
        later[ENTRY, str(added.entry_id)],
        later[RECEIPT, str(discarded.pk)],
        event_key("intraoperative.voided", discarded),
        event_key("intraoperative.received", added),
        event_key("intraoperative.corrected", changed),
    }
    void_read = middle[later[RECEIPT, str(discarded.pk)]]
    assert void_read["consultation_number"] == 1 and void_read["consultation_revision"] == 3
    assert void_read["case_id"] == case.pk and void_read["patient"]["pk"] == other_patient.pk
    added_read = middle[later[ENTRY, str(added.entry_id)]]
    assert added_read["consultation_number"] == 2 and added_read["consultation_revision"] is None
    void_row = middle[event_key("intraoperative.voided", discarded)]
    assert void_row["action"] == "Voided intraoperative consultation"
    assert void_row["consultation_number"] == 1 and void_row["consultation_revision"] == 3
    corrected_row = middle[event_key("intraoperative.corrected", changed)]
    assert corrected_row["consultation_number"] == 2 and corrected_row["consultation_revision"] == 2
    assert middle[resolving["cases.case", str(case.pk)]]["patient"]["pk"] == other_patient.pk
    kept = entries(reader, patient=duplicate.pk)
    assert not _consultations(kept)
    assert later["cases.case", str(case.pk)] in kept
    for person in (accessioner, signer):
        personal = _consultations(entries(reader, person=person.pk, source="change"))
        assert personal == {
            key: row
            for key, row in (original | _consultations(middle)).items()
            if row["source"] == "change" and row["person_id"] == person.pk
        }
    # The action on consultation 2 does not display consultation 1's void.
    _opened(client, case, signer, duplicate, earlier=[(added, other_patient)], form=added)


def test_history_records_each_distinct_void_without_extra_queries(
    client, reader, slide_case, accessioner, supervisor, other_patient, duplicate
):
    case, _ = slide_case
    original = case.patient
    same_patient = receipt(accessioner, case)
    voided(accessioner, same_patient)
    client.force_login(accessioner)
    _opened(client, case, accessioner, original)
    with CaptureQueriesContext(connection) as small:
        _opened(client, case, accessioner, original)

    more = [receipt(accessioner, case) for _ in range(5)]
    move(supervisor, case.pk, other_patient)
    voids = [(voided(accessioner, item), other_patient) for item in more]
    move(supervisor, case.pk, duplicate)
    commit_checks()
    earlier = [(item, original) for item in [same_patient, *more]]
    with CaptureQueriesContext(connection) as large:
        notes = _opened(client, case, accessioner, duplicate, earlier=earlier, voids=voids)
    assert len(large) == len(small)
    shown = entries(reader, patient=other_patient.pk, source="read", record_type=RECEIPT)
    assert {key: row["consultation_number"] for key, row in shown.items()} == {
        notes[RECEIPT, str(item.pk)]: number for number, (item, _) in enumerate(voids, 2)
    }


def test_review_displays_and_signs_only_masked_facts_and_rechecks_the_grant(
    client, reader, slide_case, signer, accessioner, supervisor, other_patient, review_grant, caplog
):
    case, _ = slide_case
    patient = case.patient
    received = receipt(accessioner, case)
    call = conversation(signer, case, message=MESSAGE)
    preliminary = result(signer, received, call_id=call.pk, preliminary=PRELIMINARY)
    preview = correlation(signer, preliminary)
    commit_checks()
    scope = {"source": "change", "record_type": RESULT, "record": preliminary.pk}
    page = url("patient", patient.pk) + "?" + urlencode(scope)
    client.force_login(reader)
    path, posted, facts = form_for(client, page)
    assert len(facts["rows"]) == 1
    assert facts["rows"][0]["consultation_revision"] == 1

    revised = result(signer, received, call_id=call.pk, preliminary=REPLACEMENT, reason=REASON)
    correlation(signer, revised, reason=REASON)
    move(supervisor, case.pk, other_patient)
    voided(signer, received, reason=REASON)
    commit_checks()
    signed = client.post(path, posted)
    assert signed.status_code == 302
    finding = Finding.objects.get()
    detail = client.get(url("finding", finding.pk))
    current = client.get(page)
    assert b"Consultation 1" in main(current) and b"revision 1" in main(current)
    assert b"Recorded intraoperative preliminary result" in main(detail)
    assert b"Consultation 1" in main(detail) and b"revision 1" in main(detail)
    for value in (
        PRELIMINARY,
        REPLACEMENT,
        REASON,
        MESSAGE,
        patient.family_name,
        call.recipient_name,
        preview.diagnosis_revision.text,
    ):
        assert value not in (
            repr(facts)
            + finding.signature.content
            + current.content.decode()
            + detail.content.decode()
            + caplog.text
        )
    assert client.post(url("reveal", patient.pk)).status_code == 403
    client.force_login(signer)
    assert client.get(page).status_code == 403

    reader.user_permissions.remove(review_grant)
    client.force_login(reader)
    for address in (page, url("person", signer.pk), url("finding", finding.pk)):
        assert client.get(address).status_code == 403
    with pytest.raises(PermissionDenied):
        activity.count(reader, DEFAULT | {"record_type": RESULT})


def test_mismatched_events_stay_searchable_without_patient_or_case_links(
    reader, accessioner, supervisor, other_patient, slide_case, another_case, make_user
):
    case, _ = slide_case
    received = receipt(accessioner, case)
    control = receipt(accessioner, another_case)
    target = received.entry
    event = AuditEvent.objects.get(object_type=RECEIPT, object_id=str(received.pk))
    copied = _copies(event)
    masked_audits = {
        _key(AuditEvent.objects.create(**(copied | changes)))
        for changes in (
            {},
            {"after": event.after | {"entry": control.entry_id}},
            {"object_type": "cases.case", "object_id": str(case.pk)},
            {"action": "intraoperative.reported"},
            {"object_id": str(2**63)},
        )
    }
    portal = make_user("invented-consultation-client", client=case.client)
    move(supervisor, case.pk, other_patient)
    discarded = voided(accessioner, received)
    history = {"kind": AccessKind.HISTORY, "patient_at_read_id": other_patient.pk}
    masked_reads = {
        ("read", str(note.pk))
        for note in (
            read(accessioner, target, patient_at_read_id=other_patient.pk),
            read(accessioner, target, kind=AccessKind.FILE, patient_at_read_id=case.patient_id),
            read(portal, target, patient_at_read_id=case.patient_id),
            read(accessioner, target),
            read(
                accessioner, received, kind=AccessKind.HISTORY, patient_at_read_id=case.patient_id
            ),
            read(
                accessioner, discarded, kind=AccessKind.HISTORY, patient_at_read_id=case.patient_id
            ),
            read(accessioner, discarded, patient_at_read_id=other_patient.pk),
            read(accessioner, discarded, kind=AccessKind.HISTORY),
            read(portal, discarded, **history),
            read(accessioner, discarded, emergency_use_id=1, **history),
            read(accessioner, discarded, occurred_at=received.recorded_at, **history),
        )
    }
    commit_checks()
    keys = [f"{source}:{row_id}" for source, row_id in masked_audits | masked_reads]
    shown = selectors.selection(reader, DEFAULT, keys=keys)["rows"]
    assert len(shown) == len(keys)
    for row in shown:
        assert not row["patient"] and not row["case_id"] and not row["inferred"]
        assert "consultation_number" not in row and "consultation_revision" not in row
    for patient_id in {case.patient_id, another_case.patient_id, other_patient.pk}:
        assert not selectors.selection(reader, DEFAULT | {"patient": patient_id}, keys=keys)["rows"]
    real = selectors.selection(
        reader, DEFAULT | {"record_type": RECEIPT, "patient": case.patient_id}
    )["rows"]
    assert {row["id"]: row["case_id"] for row in real} == {
        str(event.pk): case.pk,
        event_key("intraoperative.received", control)[1]: another_case.pk,
    }


def test_patient_and_account_filters_stay_bounded_across_pages(reader, slide_case, accessioner):
    case, _ = slide_case
    base = DEFAULT | {
        "source": "change",
        "record_type": RECEIPT,
        "person": accessioner.pk,
        "patient": case.patient_id,
    }

    def read_page(scope):
        with CaptureQueriesContext(connection) as queries:
            count = activity.count(reader, scope)
            rows = selectors.selection(reader, scope)["rows"]
        return count, rows, len(queries)

    receipt(accessioner, case)
    count, first, budget = read_page(base)
    assert count == len(first) == 1 and budget <= 10
    for _ in range(26):
        receipt(accessioner, case)
    commit_checks()
    for page, expected in ((1, set(range(3, 28))), (2, {1, 2})):
        count, rows, queries = read_page(base | {"page": page})
        assert queries == budget and count == 27
        assert {row["consultation_number"] for row in rows} == expected
        assert all(row["consultation_revision"] == 1 for row in rows)
