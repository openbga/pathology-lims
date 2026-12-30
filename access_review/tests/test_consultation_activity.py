"""Trace outside material changes and reads without selecting their protected content."""

import re

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from access_review import activity, selectors
from accounts.roles import PATIENT_CAPABILITY
from cases import corrections
from cases.models import Case
from cases.services import accession_case
from consultations import return_selectors, returns
from consultations.models import ReceiptLine, ReturnRevision, SourceRevision
from consultations.services import correct_receipt, correct_source
from consultations.tests.arrivals import DIAGNOSIS, MARKING, REFERENCE
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import consultation_type as consultation_type
from consultations.tests.conftest import receiving_location as receiving_location
from consultations.tests.conftest import referring_lab as referring_lab
from consultations.tests.conftest import referring_pathologist as referring_pathologist
from consultations.tests.conftest import referring_site as referring_site
from consultations.tests.return_helpers import cancel, commit_checks, submit
from consultations.tests.return_helpers import outside as outside
from consultations.tests.test_corrections import REASON, receipt_details, source_details
from core.models import AccessKind, AccessRecord, AuditEvent
from custody.models import CustodyEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient

from .test_activity import DEFAULT, read
from .test_merges import entries, event_key
from .test_pages import main, url

pytestmark = pytest.mark.django_db
SOURCE = "consultations.sourcerevision"
REVISION = "consultations.receiptrevision"
RETURN = "consultations.returnrevision"
CORRECTED_REFERENCE = "Example-Outside-Order-27"
CARRIER = "Example Replacement Courier"
VOID_REASON = "Invented mistaken return record."


@pytest.fixture
def consultation_case(accessioner, consultation_args):
    case = accession_case(actor=accessioner, **consultation_args())
    commit_checks()
    return Case.objects.get(pk=case.pk)


def _access(response, patient, account, expected):
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    notes = AccessRecord.objects.filter(request_ref=response["X-Request-ID"])
    assert {(note.kind, note.object_type, note.object_id) for note in notes} == expected
    assert all(
        note.patient_at_read_id == patient.pk and note.account_id == account.pk for note in notes
    )
    return {("read", str(note.pk)) for note in notes}


def _open(client, actor, case, patient, line, original, sources, revisions):
    client.force_login(actor)
    source_path = reverse("cases:consultation-source", args=[case.pk])
    item_path = reverse("cases:consultation-receipt", args=[case.pk, line.pk])
    reveal_path = reverse(
        "cases:consultation-reveal-receipt", args=[case.pk, original.pk, "marking"]
    )
    case_read = (AccessKind.RECORD, "cases.case", str(case.pk))
    source_read = _access(
        client.get(source_path),
        patient,
        actor,
        {case_read, *((AccessKind.HISTORY, SOURCE, str(row.pk)) for row in sources)},
    )
    item_read = _access(
        client.get(item_path),
        patient,
        actor,
        {
            case_read,
            (AccessKind.RECORD, "consultations.receiptline", str(line.pk)),
            *((AccessKind.HISTORY, REVISION, str(row.pk)) for row in revisions),
        },
    )
    disclosure = client.post(reveal_path)
    assert MARKING.encode() in disclosure.content
    return (
        source_read
        | item_read
        | _access(disclosure, patient, actor, {(AccessKind.REVEALED, REVISION, str(original.pk))})
    )


def _return_history(supervisor, case, destination):
    recording = submit(supervisor, case, destination)
    batch = returns.record(**recording)
    common = {"actor": supervisor, "case_id": case.pk, "batch_id": batch.pk}
    (returned,) = return_selectors.options(supervisor, case.pk).batches
    corrected = returns.correct(
        **common,
        token=returned.correct_token,
        reason=REASON,
        returned_on=returned.current.returned_on,
        carrier=CARRIER,
    )
    total = AuditEvent.objects.count()
    with pytest.raises(ValidationError):
        returns.correct(
            **common,
            token=returned.correct_token,
            reason=REASON,
            returned_on=returned.current.returned_on,
            carrier="Refused stale courier",
        )
    assert AuditEvent.objects.count() == total
    (current,) = return_selectors.options(supervisor, case.pk).batches
    voided = returns.void(**common, token=current.void_token, reason=VOID_REASON)
    commit_checks()
    initial = ReturnRevision.objects.get(batch=batch, sequence=1)
    sent = batch.lines.get().sent
    restored = CustodyEvent.objects.get(previous=sent)
    return {
        event_key("consultation.returned", initial): "Recorded consultation return",
        event_key("consultation.return_corrected", corrected): "Corrected consultation return",
        event_key("consultation.return_voided", voided): "Voided consultation return",
        event_key("custody.recorded", sent): "Custody recorded",
        event_key("custody.recorded", restored): "Custody recorded",
    }


def test_consultation_changes_and_each_historical_read_follow_the_patient_at_the_action(
    client,
    reader,
    consultation_case,
    accessioner,
    supervisor,
    viewer_accessioner,
    patient,
    other_patient,
    outside,
    monkeypatch,
    caplog,
):
    case = consultation_case
    line = ReceiptLine.objects.get()
    original = line.revisions.get()
    source = SourceRevision.objects.get()
    initial = {
        event_key("consultation.source", source): "Recorded consultation source",
        event_key("consultation.received", line): "Recorded received consultation item",
        event_key("consultation.transcribed", original): "Recorded consultation transcription",
    }
    first_reads = _open(
        client, viewer_accessioner, case, patient, line, original, [source], [original]
    )
    stale = receipt_details(viewer_accessioner, case)
    # Accession facts belong to the starting patient even at the same time as a move.
    with monkeypatch.context() as patch:
        patch.setattr(corrections, "_next_in_history", lambda _: (line.recorded_at, 1))
        moved = move(supervisor, case.pk, other_patient)
    assert moved.recorded_at == line.recorded_at
    count = AuditEvent.objects.count()
    with pytest.raises(ValidationError):
        correct_receipt(**stale)
    assert AuditEvent.objects.count() == count

    case.refresh_from_db()
    update = correct_source(
        **(source_details(supervisor, case) | {"reference": CORRECTED_REFERENCE})
    )
    transcription = correct_receipt(**receipt_details(viewer_accessioner, case))
    updated = {
        event_key("case.corrected", case): "Consultation order corrected",
        event_key("consultation.source", update): "Corrected consultation source",
        event_key(
            "consultation.transcribed", transcription
        ): "Corrected consultation transcription",
    }
    cancel(supervisor, case)
    updated[event_key("case.cancelled", case)] = "Case cancelled"
    updated.update(_return_history(supervisor, case, outside))
    second_reads = _open(
        client,
        viewer_accessioner,
        case,
        other_patient,
        line,
        original,
        [source, update],
        [original, transcription],
    )
    # Return inventory records a case history read, like the custody history page.
    return_read = read(
        accessioner, case, kind=AccessKind.HISTORY, patient_at_read_id=other_patient.pk
    )
    second_reads.add(("read", str(return_read.pk)))
    move_key = event_key("case.moved", case)
    all_keys = set(initial) | set(updated) | first_reads | second_reads | {move_key}
    all_rows = entries(reader)
    assert all_keys <= all_rows.keys()
    for owner, expected in (
        (patient, initial.keys() | first_reads),
        (other_patient, updated.keys() | second_reads),
    ):
        with CaptureQueriesContext(connection) as queries:
            rows = entries(reader, patient=owner.pk)
        assert len(queries) == 10
        assert rows.keys() & all_keys == expected | {move_key}
        assert rows[move_key]["previous"]["pk"] == patient.pk
        assert rows[move_key]["patient"]["pk"] == other_patient.pk
        for key in expected:
            row = rows[key]
            assert row["case_id"] == case.pk and row["case_number"] == case.number
            assert row["patient"]["pk"] == owner.pk
            if key in first_reads | second_reads:
                note = AccessRecord.objects.get(pk=key[1])
                assert row["action"] == AccessKind(note.kind).label and not row["inferred"]
            else:
                audit = AuditEvent.objects.get(pk=key[1])
                assert row["action"] == (initial | updated)[key]
                assert row["person"] == audit.actor.username
                assert row["at"] == selectors.instant(audit.occurred_at)
                assert row["inferred"] == (
                    audit.object_type not in (RETURN, "custody.custodyevent")
                )
        sql = " ".join(query["sql"] for query in queries).lower()
        # Ignore SQL strings such as the signout.diagnosis record type.
        identifiers = re.sub(r"'(?:[^']|'')*'", "", sql)
        for field in (
            "diagnosis",
            "designation",
            "marking",
            "description",
            "carrier",
            "submission_digest",
        ):
            assert not re.search(rf"\b{field}\b", identifiers), field

    for person in (accessioner, supervisor, viewer_accessioner):
        expected = {key for key in all_keys if all_rows[key]["person_id"] == person.pk}
        assert entries(reader, person=person.pk).keys() & all_keys == expected
    scope = DEFAULT | {
        "patient": other_patient.pk,
        "kind": AccessKind.REVEALED,
        "record_type": REVISION,
    }
    (reading,) = selectors.selection(reader, scope)["rows"]
    assert (reading["source"], reading["id"]) in second_reads

    client.force_login(reader)
    page = client.get(url("patient", other_patient.pk))
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert b"Voided consultation return" in main(page)
    assert b"Consultation return revision" in main(page)
    assert AccessRecord.objects.filter(
        request_ref=page["X-Request-ID"], account_id=reader.pk, object_type="patients.patient"
    ).exists()
    for value in (
        DIAGNOSIS.strip(),
        MARKING,
        REFERENCE,
        CORRECTED_REFERENCE,
        update.diagnosis,
        "Synthetic description",
        "Synthetic designation",
        source.submission_digest,
        REASON,
        VOID_REASON,
        CARRIER,
        outside.name,
        case.client.name,
        source.site.name,
        case.ordering_clinician.given_names,
        patient.family_name,
        other_patient.family_name,
    ):
        assert value not in str(all_rows) and value not in caplog.text
        assert value.encode() not in page.content


def test_only_exact_audit_events_and_allowed_read_targets_bind(
    reader, consultation_case, supervisor, viewer_accessioner, patient, clinic, make_user
):
    case = consultation_case
    source = SourceRevision.objects.get()
    line = ReceiptLine.objects.get()
    rev = line.revisions.get()
    changed = correct_source(
        **(source_details(supervisor, case) | {"reference": CORRECTED_REFERENCE})
    )
    for target, operation in (
        (source, "consultation.source"),
        (changed, "consultation.source"),
        (line, "consultation.received"),
        (rev, "consultation.transcribed"),
        (case, "case.corrected"),
    ):
        event = AuditEvent.objects.get(pk=event_key(operation, target)[1])
        saved = dict(
            actor_id=event.actor_id,
            action=operation,
            object_type=event.object_type,
            object_id=event.object_id,
            before=event.before,
            after=event.after,
            reason=event.reason,
        )
        for differences in (
            {},
            {"after": event.after | {"line": case.pk + 10}},
            {"reason": "Other audit reason"},
        ):
            AuditEvent.objects.create(**(saved | differences))
        scope = {"record_type": event.object_type, "record": event.object_id}
        visible = entries(reader, **scope)
        (actual,) = [row for row in visible.values() if row["id"] == str(event.pk)]
        assert actual["patient"]["pk"] == patient.pk and actual["case_id"] == case.pk
        target_events = AuditEvent.objects.filter(
            action=operation, object_type=event.object_type, object_id=event.object_id
        )
        assert sum(visible["change", str(row.pk)]["case_id"] is None for row in target_events) == 3

    portal = make_user("synthetic-consultation-client", client=clinic)
    refused = [
        read(portal, rev, kind=AccessKind.REVEALED, patient_at_read_id=patient.pk),
        read(viewer_accessioner, rev, kind=AccessKind.RECORD, patient_at_read_id=patient.pk),
        read(viewer_accessioner, rev, kind=AccessKind.REVEALED),
        read(viewer_accessioner, source, kind=AccessKind.REVEALED, patient_at_read_id=patient.pk),
    ]
    rows = entries(reader, source="read")
    for note in refused:
        assert rows["read", str(note.pk)]["case_id"] is None
        assert rows["read", str(note.pk)]["patient"] is None


def test_review_and_receipt_reveal_require_their_own_current_grants(
    client, consultation_case, reader, review_grant, viewer_accessioner, make_user
):
    case = consultation_case
    revision = ReceiptLine.objects.get().revisions.get()
    reveal = reverse("cases:consultation-reveal-receipt", args=[case.pk, revision.pk, "marking"])
    for account in (viewer_accessioner, reader):
        client.force_login(account)
        for path, response in (
            (client.post(reveal), 200 if account == viewer_accessioner else 403),
            (client.get(url("workspace")), 200 if account == reader else 403),
        ):
            assert path.status_code == response
    permission = viewer_accessioner.user_permissions.get(codename=PATIENT_CAPABILITY)
    viewer_accessioner.user_permissions.remove(permission)
    client.force_login(viewer_accessioner)
    refusal = client.post(reveal)
    assert refusal.status_code == 403
    assert not AccessRecord.objects.filter(request_ref=refusal["X-Request-ID"]).exists()

    no_role = make_user("review-without-role")
    no_role.user_permissions.add(review_grant)
    reader.user_permissions.remove(review_grant)
    for denied in (reader, no_role):
        with pytest.raises(PermissionDenied):
            activity.count(denied, DEFAULT | {"record_type": REVISION})
        client.force_login(denied)
        assert client.get(url("workspace"), {"record_type": REVISION}).status_code == 403
