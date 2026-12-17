"""Direct SQL and ordinary ORM inserts must preserve the same evidence as the services."""

import hashlib
from datetime import timedelta
from importlib import import_module
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from attachments import services as attachments
from attachments.inspection import inspect_bytes
from attachments.models import Attachment, AttachmentBlob
from attachments.tests.conftest import PDF
from core.audit import record_event
from custody.tests.helpers import edit
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from referrals import dispatch, sources
from referrals import dispatch_selectors as requests
from referrals.models import Source, SourceLocation, SourceReview, SourceWithdrawal
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, decision, immediate
from .test_dispatch import outside as outside
from .test_dispatch_storage import _entry
from .test_sources import NAME, NUMBER, SECOND, action, intake
from .test_sources import sent as sent

pytestmark = pytest.mark.django_db


def _facts(sent, actor):
    return dict(
        actor=actor,
        dispatch_revision=sent.revisions.order_by("-sequence").first(),
        case_revision=sent.case.revision,
        patient_id=sent.case.patient_id,
        patient_revision=sent.case.patient.revision,
        submission_id=uuid4(),
    )


def _new(sent, actor, **changes):
    return Source.objects.create(
        **(
            _facts(sent, actor)
            | dict(dispatch=sent, sequence=1, report_number=NUMBER, location_count=1)
            | changes
        )
    )


def _place(source, **changes):
    return SourceLocation.objects.create(
        **(
            dict(source=source, position=1, laboratory_revision=source.dispatch.laboratory_revision)
            | changes
        )
    )


def _file(source, data=PDF, **changes):
    return Attachment.objects.create(
        **(
            dict(
                owner_type="referrals.source",
                owner_id=str(source.pk),
                uploaded_by=source.actor,
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                original_name="original.pdf",
                extension="pdf",
                content_type="application/pdf",
            )
            | changes
        )
    )


def _source_event(source):
    record_event(
        actor=source.actor,
        action="referrals.source",
        obj=source,
        after={
            "source": source.pk,
            "sequence": source.sequence,
            "dispatch": source.dispatch_id,
            "case": source.dispatch.case_id,
        },
    )


def test_source_requires_current_eligible_dispatch_authority_patient_and_chronology(
    sent,
    case,
    supervisor,
    viewer_accessioner,
    accessioner,
    viewer_signer,
):
    revision = sent.revisions.get()
    for change in (
        {"actor": accessioner},
        {"actor": viewer_signer},
        {"patient_id": case.patient_id + 1000},
        {"case_revision": 404},
        {"patient_revision": 404},
        {"move_id": 404},
        {"target_id": 404},
        {"patient_confirmed": True},
        {"dispatch_id": 404},
        {"recorded_at": timezone.now() - timedelta(days=1)},
        {"report_number": "\t"},
        {"reason": "Unexpected"},
        {"sequence": 2, "reason": "No prior"},
        {"location_count": 0},
        {"sequence": 0},
        {"dispatch_revision_id": 404},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            _new(sent, **({"actor": viewer_accessioner} | change))
    dispatch.correct(**correction(supervisor, sent, test="Updated request"))
    with pytest.raises(IntegrityError, match="latest signature"), transaction.atomic():
        _new(sent, supervisor, dispatch_revision=revision)
    dispatch.cancel(**decision(supervisor, sent, "cancel"))
    with pytest.raises(IntegrityError, match="latest signature"), transaction.atomic():
        _new(sent, supervisor)
    assert not Source.objects.exists()


def test_database_requires_full_roster_and_active_locations(sent, supervisor, outside):
    for missing in ("last place", "attachment"):
        with pytest.raises(IntegrityError, match="every performing"), transaction.atomic():
            source = _new(sent, supervisor, location_count=2 if missing == "last place" else 1)
            _place(source)
            if missing == "last place":
                _file(source)
            immediate()
    for position in (0, 2):
        with pytest.raises(IntegrityError), transaction.atomic():
            _place(_new(sent, supervisor), position=position)
    with pytest.raises(IntegrityError), transaction.atomic():
        source = _new(sent, supervisor, location_count=2)
        _place(source)
        _place(source, position=2)
    edit(supervisor, outside.location_revision.location, is_active=False)
    with pytest.raises(IntegrityError, match="performing location"), transaction.atomic():
        _place(_new(sent, supervisor))
    assert not Source.objects.exists()


def test_one_canonical_file_and_exact_actor(sent, supervisor, viewer_accessioner):
    for change in (
        {"owner_id": "0"},
        {"owner_id": "001"},
        {"owner_id": "missing"},
        {"owner_id": "9999999999999999999999999999"},
        {"original_name": NAME},
        {"content_type": "image/jpeg"},
        {"extension": "png"},
        {"scan_status": "other"},
        {"uploaded_by": viewer_accessioner},
        {"withdrawn_at": timezone.now(), "withdrawn_by": supervisor, "withdrawal_reason": "Test"},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            _file(_new(sent, supervisor), **change)
    source = sources.upload(**intake(supervisor, sent))
    with pytest.raises(IntegrityError), transaction.atomic():
        _file(source, data=SECOND)
    with pytest.raises(IntegrityError), transaction.atomic():
        _file(source, owner_id=f"0{source.pk}")
    with pytest.raises(IntegrityError), transaction.atomic():
        _place(source, position=2)
    immediate()
    assert Attachment.objects.count() == 1


@pytest.mark.parametrize(
    "defect", ["missing", "size", "hash", "content", "body", "structure", "audit"]
)
def test_database_checks_the_pdf_and_private_audit(sent, supervisor, defect):
    expected = "private file audit" if defect == "audit" else "exact PDF"
    with pytest.raises(IntegrityError, match=expected), transaction.atomic():
        source = _new(sent, supervisor)
        _place(source)
        _source_event(source)
        data = {"content": b"Not a PDF", "structure": b"%PDF-1.4\n%%EOF"}.get(defect, PDF)
        changes = {"size": {"size": len(PDF) + 1}, "hash": {"sha256": "0" * 64}}.get(defect, {})
        file = _file(source, data, **changes)
        if defect != "missing":
            AttachmentBlob.objects.create(
                attachment=file, data=SECOND if defect == "body" else data
            )
        if defect == "audit":
            record_event(
                actor=supervisor,
                action="attachment.added",
                obj=file,
                after={"owner_type": file.owner_type, "owner_id": file.owner_id, "size": file.size},
            )
        immediate()
    assert not Source.objects.exists() and not Attachment.objects.exists()


def test_no_duplicate_even_by_sql_and_no_restoration_without_authority(
    sent,
    supervisor,
    viewer_accessioner,
):
    first = sources.upload(**intake(supervisor, sent))
    immediate()
    for actor in (supervisor, viewer_accessioner):
        if actor == viewer_accessioner:
            sources.withdraw(**action(supervisor, sent))
            immediate()
        with pytest.raises(IntegrityError, match="exact PDF"), transaction.atomic():
            next_row = _new(sent, actor, sequence=2, reason="Same information")
            _place(next_row)
            _source_event(next_row)
            attachments.attach(
                actor=actor, owner=next_row, files=[inspect_bytes("original.pdf", PDF)]
            )
            immediate()
    assert Source.objects.get() == first


def test_source_action_audits_and_atomic_withdrawal_are_required(
    sent, supervisor, viewer_accessioner
):
    with pytest.raises(IntegrityError, match="audit event"), transaction.atomic():
        source = _new(sent, supervisor)
        _place(source)
        attachments.attach(
            actor=supervisor, owner=source, files=[inspect_bytes("original.pdf", PDF)]
        )
        immediate()
    source = sources.upload(**intake(supervisor, sent))
    immediate()
    with pytest.raises(IntegrityError, match="reviewed withdrawal"), transaction.atomic():
        Attachment.objects.update(
            withdrawn_at=timezone.now(), withdrawn_by=supervisor, withdrawal_reason="Not reviewed"
        )
    with pytest.raises(IntegrityError, match="Withdraw the file"), transaction.atomic():
        SourceWithdrawal.objects.create(source=source, **_facts(sent, supervisor))
        immediate()
    with pytest.raises(IntegrityError, match="staff authority"), transaction.atomic():
        SourceWithdrawal.objects.create(source=source, **_facts(sent, viewer_accessioner))
    with pytest.raises(IntegrityError), transaction.atomic():
        SourceReview.objects.create(source=source, reason="No move", **_facts(sent, supervisor))
    for change in ({"reason": ""}, {"submission_id": source.submission_id}, {"sequence": 3}):
        with pytest.raises(IntegrityError), transaction.atomic():
            _new(sent, supervisor, **({"sequence": 2, "reason": "Correction"} | change))
    assert not SourceWithdrawal.objects.exists() and not Attachment.objects.get().is_withdrawn


def test_retained_records_and_reverse_guard(sent, supervisor, other_patient):
    from emergency.tests.test_case_moves_and_cancellations import move

    source = sources.upload(**intake(supervisor, sent))
    move(supervisor, sent.case_id, other_patient)
    sources.review(**action(supervisor, sent, "review"))
    sources.withdraw(**action(supervisor, sent))
    immediate()
    for model in (
        Source,
        SourceReview,
        SourceWithdrawal,
        SourceLocation,
        Attachment,
        AttachmentBlob,
    ):
        table = connection.ops.quote_name(model._meta.db_table)
        column = connection.ops.quote_name(model._meta.pk.column)
        for sql in (f"UPDATE {table} SET {column} = {column}", f"DELETE FROM {table}"):
            with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql)
    with (
        pytest.raises(DatabaseError, match="must be retained"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(import_module("referrals.migrations.0004_sources").REVERSE)
    assert Source.objects.get() == source and Attachment.objects.get().is_withdrawn


def test_cancel_or_void_by_sql_cannot_hide_a_withdrawn_source(sent, supervisor):
    fields = sent.revisions.get()
    sources.upload(**intake(supervisor, sent))
    sources.withdraw(**action(supervisor, sent))
    for terminal in ("cancelled", "voided"):
        with pytest.raises(IntegrityError, match="current send-out"), transaction.atomic():
            _entry(
                sent,
                supervisor,
                sequence=2,
                action=terminal,
                reason="Not eligible",
                **{name: getattr(fields, name) for name in dispatch.DETAILS},
            )
    assert requests.reportable().get() == sent


@pytest.mark.django_db(transaction=True)
def test_upgrade_keeps_prior_attachments_and_dispatch_history(sent, supervisor):
    executor = MigrationExecutor(connection)
    original = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("referrals", "0003_internal_work")])
        with transaction.atomic():
            (file,) = attachments.attach(
                actor=supervisor, owner=sent.case, files=[inspect_bytes("example.pdf", PDF)]
            )
        before = list(sent.revisions.values())
        assert requests.detail(supervisor, sent.case_id, sent.pk).cancel_token
    finally:
        MigrationExecutor(connection).migrate(original)
    assert list(sent.revisions.values()) == before and not Source.objects.exists()
    assert bytes(attachments.file_bytes(file)) == PDF
    source = sources.upload(**intake(supervisor, sent))
    assert (
        source.dispatch_id == sent.pk
        and not requests.detail(supervisor, sent.case_id, sent.pk).void_token
    )
