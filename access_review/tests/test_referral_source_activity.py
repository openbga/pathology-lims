"""The original's protected reads and later decisions can concern different patients."""

import re

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from access_review import activity, selectors, services
from access_review.models import Finding
from attachments import services as attachments
from attachments.models import Attachment
from cases import corrections
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core import access
from core.audit import record_event
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from referrals import source_selectors, sources, stopping
from referrals.tests.test_dispatch import immediate
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_sources import NAME, NUMBER, SECOND, action, intake, reveal_request
from referrals.tests.test_sources import sent as sent
from referrals.tests.test_waiting import stop
from stations.tests.conftest import *  # noqa: F403 - synthetic send-out material

from .test_activity import DEFAULT, read
from .test_merges import entries, event_key
from .test_pages import url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
SOURCE = "referrals.source"
ATTACHMENT = "attachments.attachment"
REPLACEMENT = "Example-002-PRIVATE"


def _open_original(client, actor, source, file, expected_number):
    request = reveal_request(actor)
    dispatch = source.dispatch
    assert (
        source_selectors.reveal_number(request, dispatch.case_id, dispatch.pk, source.pk)
        == expected_number
    )
    (reveal,) = access.noted(request)
    access.write(request)
    client.force_login(actor)
    response = client.get(reverse("attachments:download", args=[file.pk]))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    download = AccessRecord.objects.get(request_ref=response["X-Request-ID"])
    for note, kind in ((reveal, AccessKind.REVEALED), (download, AccessKind.FILE)):
        assert note.kind == kind and note.patient_at_read_id == source.patient_id
        assert note.account_id == actor.pk and note.capacity == AccessCapacity.LABORATORY
    return {("read", str(reveal.pk)), ("read", str(download.pk))}


def _private(file, outside):
    return (
        NAME,
        NUMBER.strip(),
        REPLACEMENT,
        "original.pdf",
        file.download_name,
        file.sha256,
        file.content_type,
        "%PDF-",
        "Updated original.",
        "Synthetic decision.",
        "No replacement will come.",
        outside.name,
        outside.address,
    )


def test_original_reads_follow_receipt_and_decisions_follow_the_patient_at_each_step(
    client,
    reader,
    sent,
    outside,
    supervisor,
    viewer_accessioner,
    patient,
    other_patient,
    duplicate,
    monkeypatch,
    caplog,
):
    first = sources.upload(**intake(viewer_accessioner, sent))
    file = Attachment.objects.get()
    tie = AuditEvent.objects.get(action="referrals.source").occurred_at
    with monkeypatch.context() as patch:
        patch.setattr(corrections, "_next_in_history", lambda _case: (tie, 1))
        moved = move(supervisor, sent.case_id, other_patient)
    assert moved.recorded_at == tie
    checked = sources.review(**action(viewer_accessioner, sent, "review"))
    withdrawn = sources.withdraw(**action(supervisor, sent))
    stopped = stopping.stop_waiting(**stop(supervisor, sent))
    merge(supervisor, duplicate, other_patient)
    current = sources.upload(**intake(supervisor, sent, SECOND, report_number=REPLACEMENT))
    newer = Attachment.objects.get(owner_type=SOURCE, owner_id=str(current.pk))
    expected = {
        patient.pk: {
            event_key("referrals.source", first),
            event_key("attachment.added", file),
            *_open_original(client, supervisor, first, file, NUMBER),
        },
        other_patient.pk: {
            event_key("referrals.source_review", checked),
            event_key("referrals.source_withdrawal", withdrawn),
            event_key("referrals.wait_stopped", stopped),
            event_key("attachment.withdrawn", file),
        },
        duplicate.pk: {
            event_key("referrals.source", current),
            event_key("attachment.added", newer),
            *_open_original(client, viewer_accessioner, current, newer, REPLACEMENT),
        },
    }
    keys = set().union(*expected.values())
    for owner, wanted in expected.items():
        with CaptureQueriesContext(connection) as queries:
            rows = entries(reader, patient=owner)
        assert len(queries) == 10
        assert rows.keys() & keys == wanted
        for key in wanted:
            row = rows[key]
            assert row["case_id"] == sent.case_id and row["case_number"] == sent.case.number
            assert row["patient"]["pk"] == owner and not row["inferred"]
            assert not row["previous"] and not row["also_held"]
        # Match the file column exactly. Django checks permissions via django_content_type.
        sql = " ".join(query["sql"] for query in queries).lower()
        for forbidden in (
            "report_number",
            "attachments_attachmentblob",
            "sha256",
            "size",
            "original_name",
            "content_type",
            "withdrawal_reason",
            "referrals_sourcelocation",
            "family_name",
            "given_names",
        ):
            assert not re.search(rf"\b{forbidden}\b", sql), forbidden
        for private in (
            *_private(file, outside),
            newer.sha256,
            patient.family_name,
            other_patient.family_name,
            duplicate.family_name,
        ):
            assert private not in str(rows) + caplog.text
    found = entries(reader, record_type=ATTACHMENT, record=str(file.pk))
    assert found[event_key("attachment.added", file)]["person_id"] == viewer_accessioner.pk
    assert found[event_key("attachment.withdrawn", file)]["person_id"] == supervisor.pk
    assert len(found) == 3


def test_only_the_exact_source_and_file_audits_bind_even_after_withdrawal(
    reader,
    sent,
    supervisor,
    viewer_accessioner,
    patient,
    other_patient,
):
    source = sources.upload(**intake(viewer_accessioner, sent))
    file = Attachment.objects.get()
    move(supervisor, sent.case_id, other_patient)
    review = sources.review(**action(supervisor, sent, "review"))
    withdrawal = sources.withdraw(**action(supervisor, sent))
    stopped = stopping.stop_waiting(**stop(supervisor, sent))
    for record, operation, owner, wrong in (
        (source, "referrals.source", patient, {"dispatch": sent.pk + 1}),
        (file, "attachment.added", patient, {"owner_id": source.pk}),
        (review, "referrals.source_review", other_patient, {"source": source.pk + 1}),
        (withdrawal, "referrals.source_withdrawal", other_patient, {"sequence": 2}),
        (stopped, "referrals.wait_stopped", other_patient, {"sequence": 2}),
        (file, "attachment.withdrawn", other_patient, {"withdrawn": False}),
    ):
        label = record._meta.label_lower
        event = AuditEvent.objects.get(
            action=operation, object_type=label, object_id=str(record.pk)
        )
        saved = dict(
            object_type=label,
            object_id=str(record.pk),
            actor=event.actor,
            action=event.action,
            before=event.before,
            after=event.after,
            occurred_at=event.occurred_at,
        )
        other = supervisor if event.actor_id == viewer_accessioner.pk else viewer_accessioner
        forged = {
            ("change", str(AuditEvent.objects.create(**(saved | difference)).pk))
            for difference in (
                {"actor": other},
                {"object_id": f"0{record.pk}"},
                {"object_id": str(2**63)},
                {"action": "referrals.source_review" if record != review else "referrals.source"},
                {"before": {"withdrawn": True}},
                {"after": event.after | wrong},
                {"reason": "Unrelated example."},
                {},  # Exact copy, outside the transaction that made the record.
            )
        }
        filters = {"record_type": label, "source": "change"}
        real = ("change", str(event.pk))
        assert entries(reader, patient=owner.pk, **filters).keys() == {real}
        rows = entries(reader, **filters)
        assert rows[real]["patient"]["pk"] == owner.pk
        assert all(rows[key]["patient"] is None and rows[key]["case_id"] is None for key in forged)


def test_ambiguous_source_and_file_changes_cannot_take_the_recorded_reads(
    client,
    reader,
    sent,
    supervisor,
    patient,
    monkeypatch,
):
    def twice(**values):
        record_event(**values)
        record_event(**values)

    with monkeypatch.context() as patch:
        patch.setattr(sources, "record_event", twice)
        patch.setattr(attachments, "record_event", twice)
        source = sources.upload(**intake(supervisor, sent))
    immediate()
    file = Attachment.objects.get()
    opened = _open_original(client, supervisor, source, file, NUMBER)
    for label in (SOURCE, ATTACHMENT):
        changes = entries(reader, source="change", record_type=label)
        assert len(changes) == 2
        assert all(row["case_id"] is None and row["patient"] is None for row in changes.values())
        (key,) = entries(reader, patient=patient.pk, record_type=label)
        assert key in opened


def test_inconsistent_source_reads_are_searchable_but_never_in_a_patient_report(
    reader,
    sent,
    supervisor,
    patient,
    other_patient,
    make_user,
    clinic,
    make_use,
    user_with_emergency,
):
    source = sources.upload(**intake(supervisor, sent))
    file = Attachment.objects.get()
    move(supervisor, sent.case_id, other_patient)
    portal = make_user("portal-review-original", client=clinic)
    use = make_use(user_with_emergency, sent.case, patient_at_start_id=other_patient.pk)
    for record, kind in ((source, AccessKind.REVEALED), (file, AccessKind.FILE)):
        expected = dict(
            object_type=record._meta.label_lower,
            object_id=str(record.pk),
            account=supervisor,
            kind=kind,
            capacity=AccessCapacity.LABORATORY,
            patient_at_read_id=patient.pk,
        )
        # A malformed file reference identifies no owner and supplies no patient here.
        missing = {"patient_at_read_id": None} if record == file else {}
        unknown = {
            ("read", str(AccessRecord.objects.create(**(expected | delta)).pk))
            for delta in (
                {"object_id": f"0{record.pk}", **missing},
                {"object_id": str(2**63), **missing},
                {"kind": AccessKind.HISTORY},
                {"patient_at_read_id": None},
                {"patient_at_read_id": other_patient.pk},
                {"capacity": AccessCapacity.CLIENT, "account": portal},
                {"account": user_with_emergency, "emergency_use_id": use.pk},
            )
        }
        filters = {"record_type": expected["object_type"], "source": "read"}
        for person in (patient, other_patient):
            assert not entries(reader, patient=person.pk, **filters)
        all_rows = entries(reader, **filters)
        assert all_rows.keys() == unknown
        assert all(not row["case_id"] and not row["patient"] for row in all_rows.values())


def test_missing_file_keeps_only_explicit_legacy_links(
    reader,
    a_case,
    user_with_emergency,
    make_use,
    supervisor,
    patient,
    other_patient,
):
    use = make_use(user_with_emergency, a_case, patient_at_start_id=patient.pk)
    missing = Attachment(pk=2**63 - 1)
    known = read(supervisor, missing, kind=AccessKind.FILE, patient_at_read_id=other_patient.pk)
    marked = read(user_with_emergency, missing, kind=AccessKind.FILE, emergency_use_id=use.pk)
    unlinked = read(supervisor, missing, kind=AccessKind.FILE)
    scope = {"record_type": ATTACHMENT, "source": "read"}
    rows = entries(reader, **scope)
    assert rows[("read", str(unlinked.pk))]["patient"] is None
    assert rows[("read", str(unlinked.pk))]["case_id"] is None
    for owner, record in ((other_patient, known), (patient, marked)):
        key = ("read", str(record.pk))
        assert entries(reader, patient=owner.pk, **scope) == {key: rows[key]}
        assert rows[key]["patient"]["pk"] == owner.pk and not rows[key]["inferred"]
    assert rows[("read", str(known.pk))]["case_id"] is None
    assert rows[("read", str(marked.pk))]["use_id"] == use.pk
    assert rows[("read", str(marked.pk))]["case_id"] == a_case.pk


@pytest.mark.confirmation
def test_signed_original_activity_remains_exact_after_later_decisions(
    client,
    reader,
    sent,
    outside,
    supervisor,
    viewer_accessioner,
    patient,
    other_patient,
):
    actor = viewer_accessioner
    source = sources.upload(**intake(actor, sent))
    file = Attachment.objects.get()
    reads = _open_original(client, actor, source, file, NUMBER)
    page = url("person", actor.pk)
    with pytest.raises(PermissionDenied):
        activity.count(actor, DEFAULT | {"record_type": SOURCE})
    with pytest.raises(PermissionDenied):
        selectors.selection(actor, DEFAULT | {"record_type": ATTACHMENT})
    assert client.get(page).status_code == 403
    client.force_login(reader)
    path, posted, facts = form_for(client, page)
    assert {(row["source"], row["id"]) for row in facts["rows"]} == reads | {
        event_key("referrals.source", source),
        event_key("attachment.added", file),
    }
    assert client.post(path, posted).status_code == 302
    finding = Finding.objects.get()
    content = finding.signature.content
    move(supervisor, sent.case_id, other_patient)
    sources.review(**action(actor, sent, "review"))
    sources.withdraw(**action(supervisor, sent))
    assert len(entries(reader, person=actor.pk)) == 5
    finding.refresh_from_db()
    response = client.get(url("finding", finding.pk))
    assert response.status_code == 200 and finding.signature.content == content
    assert response.context["facts"]["rows"] == facts["rows"]
    assert all(row["patient"]["number"] == patient.number for row in facts["rows"])
    signed = AuditEvent.objects.get(action=services.SIGNED)
    for private in (*_private(file, outside), patient.family_name, other_patient.number):
        assert private not in str(facts)
        assert private not in content
        assert private not in response.content.decode()
        assert private not in str(signed.after)
