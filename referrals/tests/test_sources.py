"""Synthetic originals. No filename, number or plain digest on an ordinary page."""

import hashlib
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from attachments import owners
from attachments import services as files
from attachments.inspection import inspect_bytes
from attachments.models import Attachment, AttachmentBlob
from attachments.tests.conftest import PDF
from cases.tests import issued
from core import access, patient_information
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule
from custody.tests.helpers import edit, location
from emergency.tests.conftest import grant_emergency as grant_emergency
from emergency.tests.conftest import make_use as make_use
from emergency.tests.test_case_moves_and_cancellations import move as move_patient
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from patients.services import update_patient
from referrals import directory, dispatch, returns, sources
from referrals import dispatch_selectors as requests
from referrals import source_selectors as read
from referrals.models import Dispatch, Source, SourceLocation, SourceReview, SourceWithdrawal
from reports.models import ReportVersion
from reports.tests.conftest import sign
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, decision, immediate, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside

pytestmark = pytest.mark.django_db

NAME = "ExampleSensitiveName.PDF"
NUMBER = "  000017-Ö/ZZ  "
SECOND = PDF.replace(b"612 792", b"612 800")


@pytest.fixture
def sent(case, material, supervisor, outside):
    return dispatch.send(**sending(supervisor, case, outside, material.direct))


def intake(user, sent, data=PDF, *, name=NAME, **overrides):
    page = read.history(user, sent.case_id, sent.pk)
    return (
        dict(
            actor=user,
            case_id=sent.case_id,
            dispatch_id=sent.pk,
            token=page.token,
            report_number=NUMBER,
            laboratory_revision_ids=[sent.laboratory_revision_id],
            upload=SimpleUploadedFile(name, data, content_type="image/jpeg"),
            reason="Updated original." if page.rows else "",
            patient_confirmed=page.patient_changed,
        )
        | overrides
    )


def action(user, sent, name="withdraw", *, index=0):
    row = read.history(user, sent.case_id, sent.pk).rows[index]
    return dict(
        actor=user,
        case_id=sent.case_id,
        dispatch_id=sent.pk,
        source_id=row.pk,
        token=getattr(row, f"{name}_token"),
        reason="Synthetic decision.",
    )


def reveal_request(user):
    req = RequestFactory().post("/")
    req.user = user
    req.session = {}
    return req


def ready(source):
    with connection.cursor() as cursor:
        cursor.execute("SELECT referrals_source_ready(%s)", [source.pk])
        return cursor.fetchone()[0]


def test_unchanged_pdf_number_location_order_and_history(
    sent, outside, supervisor, viewer_accessioner, billing, caplog
):
    place = location(supervisor, "BRANCH", "external")
    other = directory.create_laboratory(
        actor=supervisor,
        code="OTHER",
        name="Other example",
        address="Example street\nExampleland",
        location_revision_id=place.revisions.get().pk,
    ).revisions.get()
    fields = intake(viewer_accessioner, sent, laboratory_revision_ids=[other.pk, outside.pk])
    source = sources.upload(**fields)
    assert source == sources.upload(**fields)
    immediate()
    assert ready(source) and source.patient_id == sent.case.patient_id
    assert source.actor == viewer_accessioner and source.sequence == 1
    assert source.dispatch_revision == sent.revisions.get()
    assert not source.target_id and "report_number" in source.get_deferred_fields()
    assert "report_number" in Source.objects.get().get_deferred_fields()
    assert "report_number" in patient_information.fields_of(source)
    file = Attachment.objects.get()
    assert file.uploaded_by == viewer_accessioner and file.uploaded_at == source.recorded_at
    assert file.original_name == fields["upload"].name == "original.pdf"
    assert file.owner_type == "referrals.source" and file.owner_id == str(source.pk)
    assert bytes(AttachmentBlob.objects.get().data) == PDF
    assert file.size == len(PDF) and file.sha256 == hashlib.sha256(PDF).hexdigest()
    assert file.content_type == "application/pdf" and file.extension == "pdf"
    assert not requests.detail(supervisor, sent.case_id, sent.pk).cancel_token
    assert not requests.detail(supervisor, sent.case_id, sent.pk).void_token
    reader = reveal_request(supervisor)
    assert read.reveal_number(reader, sent.case_id, sent.pk, source.pk) == NUMBER
    (record,) = access.noted(reader)
    assert record.kind == AccessKind.REVEALED and record.object_type == "referrals.source"
    assert record.object_id == str(source.pk) and record.account_id == supervisor.pk
    assert (
        record.patient_at_read_id == source.patient_id
        and record.capacity == AccessCapacity.LABORATORY
    )
    with CaptureQueriesContext(connection) as queries:
        history = read.history(billing, sent.case_id, sent.pk)
    assert not history.token and not history.can_upload and not history.laboratories
    (row,) = history.rows
    assert row.current and not row.can_read and row.attachment_id is None
    assert [p.pk for p in row.locations] == [other.pk, outside.pk]
    assert row.locations[0].address == other.address
    assert not row.review_token and not row.withdraw_token
    assert not any(
        name in str(list(queries)) for name in ("report_number", "sha256", "attachmentblob")
    )
    audit = list(
        AuditEvent.objects.filter(action__in=("attachment.added", "referrals.source")).values()
    )
    assert len(audit) == 2
    assert AuditEvent.objects.get(action="attachment.added").after == {
        "owner_type": "referrals.source",
        "owner_id": str(source.pk),
    }
    for value in (NAME, NUMBER.strip(), file.sha256, "original.pdf", "%PDF"):
        assert value not in str((history, audit, fields["token"], source)) + caplog.text
    edit(supervisor, place, is_active=False)
    assert read.history(supervisor, sent.case_id, sent.pk).rows[0].locations == row.locations


def test_upload_authority(
    sent, supervisor, viewer_accessioner, accessioner, make_user, clinic, billing, viewer_signer
):
    allowed = intake(viewer_accessioner, sent)
    portal = make_user("outside-account", client=clinic)
    for user in (
        portal,
        make_user("no-role", grant=True),
        billing,
        viewer_signer,
        make_user("admin-without-grant", "admin"),
        accessioner,
    ):
        with CaptureQueriesContext(connection) as queries, pytest.raises(PermissionDenied):
            sources.upload(**(allowed | {"actor": user}))
        assert not any("patients_patient" in q["sql"] for q in queries)
    with pytest.raises(PermissionDenied):
        read.history(portal, sent.case_id, sent.pk)
    with pytest.raises(ValidationError):
        sources.upload(**(allowed | {"actor": supervisor}))
    grant = viewer_accessioner.user_permissions.get()
    CapabilityEnd.objects.create(
        user=viewer_accessioner, permission=grant, ends_at=timezone.now() - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        sources.upload(**allowed)
    assert not read.history(viewer_accessioner, sent.case_id, sent.pk).token
    viewer_accessioner.groups.get().permissions.add(grant)
    source = sources.upload(**allowed)
    assert source.actor == viewer_accessioner
    viewer_accessioner.groups.get().permissions.clear()
    with pytest.raises(PermissionDenied):
        sources.upload(**allowed)
    with pytest.raises(PermissionDenied):
        sources.withdraw(**(action(supervisor, sent) | {"actor": viewer_accessioner}))
    assert Source.objects.count() == 1 and not SourceWithdrawal.objects.exists()
    immediate()


@pytest.mark.parametrize(
    "invalid",
    [
        {"name": "private.txt"},
        {"name": "bad.pdf.exe"},
        {"name": "bad.pdf\n"},
        {"data": b""},
        {"data": b"<html>example</html>"},
        {"data": b"%PDF-1.4\n%%EOF"},
        {"data": b"hidden"},
        {"upload": None},
        {"upload": [PDF, PDF]},
        {"report_number": ""},
        {"report_number": " "},
        {"report_number": "\0"},
        {"report_number": "x" * 161},
        {"report_number": 7},
        {"report_number": "\ud801"},
        {"laboratory_revision_ids": []},
        {"laboratory_revision_ids": [True]},
        {"laboratory_revision_ids": [987654]},
        {"laboratory_revision_ids": None},
        {"reason": "Unexpected"},
        {"patient_confirmed": True},
        {"token": "tampered"},
    ],
)
def test_upload_refusal_never_echoes_input(sent, supervisor, invalid, caplog):
    fields = intake(supervisor, sent, **invalid)
    with pytest.raises(ValidationError) as error:
        sources.upload(**fields)
    for value in (
        NAME,
        NUMBER.strip(),
        invalid.get("name", "synthetic-test-name"),
        "original.pdf",
        "%PDF",
        "hidden",
    ):
        assert value not in str(error.value) + caplog.text
    assert not Source.objects.exists() and not Attachment.objects.exists()


def test_actual_limits_and_duplicate_places(sent, outside, supervisor, settings):
    fields = intake(supervisor, sent)
    with pytest.raises(ValidationError):
        sources.upload(**(fields | {"laboratory_revision_ids": [outside.pk, outside.pk]}))
    for setting in (
        "ATTACHMENT_MAX_FILE_BYTES",
        "ATTACHMENT_MAX_ENTRY_BYTES",
        "ATTACHMENT_MAX_FILES",
    ):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(settings, setting, 0, raising=False)
            fields["upload"].size = 0
            with pytest.raises(ValidationError) as error:
                sources.upload(**fields)
            for marker in (NAME, str(len(PDF)), hashlib.sha256(PDF).hexdigest(), "original.pdf"):
                assert marker not in str(error.value)
    assert not Source.objects.exists() and not AttachmentBlob.objects.exists()


def test_stale_or_changed_submission_has_no_side_effect(
    sent, supervisor, viewer_accessioner, outside, another_case
):
    stale = intake(supervisor, sent)
    correction_entry = dispatch.correct(**correction(supervisor, sent, test="Corrected request"))
    with pytest.raises(ValidationError):
        sources.upload(**stale)
    fields = intake(supervisor, sent)
    for key, value in (
        ("case_id", another_case.pk),
        ("dispatch_id", sent.pk + 1),
        ("token", fields["token"] + "!"),
        ("actor", viewer_accessioner),
    ):
        with pytest.raises(ValidationError):
            sources.upload(**(fields | {key: value}))
    source = sources.upload(**fields)
    assert source.dispatch_revision == correction_entry
    for change in (
        {"report_number": NUMBER.strip()},
        {"upload": SimpleUploadedFile(NAME, SECOND)},
        {"laboratory_revision_ids": [outside.pk + 1]},
        {"reason": "Changed"},
    ):
        with pytest.raises(ValidationError):
            sources.upload(**(fields | change))
    replacement = intake(supervisor, sent, SECOND)
    for change in (
        {"upload": SimpleUploadedFile(NAME, PDF)},
        {"reason": " "},
        {"reason": "x" * 1001},
    ):
        with pytest.raises(ValidationError):
            sources.upload(**(replacement | change))
    edit(supervisor, outside.location_revision.location, name="Renamed place")
    with pytest.raises(ValidationError):
        sources.upload(**replacement)
    assert Source.objects.get() == source and Attachment.objects.count() == 1


def test_patient_revision_and_move(
    sent, supervisor, patient, other_patient, viewer_accessioner, client
):
    stale = intake(supervisor, sent)
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        family_name="UpdatedSynthetic",
        reason="Example edit.",
    )
    with pytest.raises(ValidationError):
        sources.upload(**stale)
    fields = intake(supervisor, sent)
    with CaptureQueriesContext(connection) as allowed:
        source = sources.upload(**fields)
    held = [q["sql"] for q in allowed if 'FROM "patients_patient"' in q["sql"]]
    assert len(held) == 1 and 'SELECT "id"' in held[0] and "FOR SHARE" in held[0]
    assert not any(field in str(list(allowed)) for field in ("birth_date", "given_names"))
    old_upload = intake(supervisor, sent, SECOND)
    old_withdraw = action(supervisor, sent)
    move_patient(supervisor, sent.case_id, other_patient)
    assert not ready(source)
    for operation, payload in (
        (sources.upload, fields),
        (sources.upload, old_upload),
        (sources.withdraw, old_withdraw),
    ):
        with pytest.raises(ValidationError):
            operation(**payload)
    page = read.history(viewer_accessioner, sent.case_id, sent.pk)
    assert page.patient_changed and page.rows[0].needs_review and page.rows[0].review_token
    assert not page.rows[0].withdraw_token
    newer = intake(viewer_accessioner, sent, SECOND)
    with pytest.raises(ValidationError):
        sources.upload(**(newer | {"patient_confirmed": False}))
    req = reveal_request(supervisor)
    assert read.reveal_number(req, sent.case_id, sent.pk, source.pk) == NUMBER
    assert access.noted(req)[0].patient_at_read_id == patient.pk
    client.force_login(viewer_accessioner)
    assert (
        client.get(reverse("attachments:download", args=[page.rows[0].attachment_id])).content
        == PDF
    )
    assert AccessRecord.objects.get(kind=AccessKind.FILE).patient_at_read_id == patient.pk
    review = action(viewer_accessioner, sent, "review")
    with pytest.raises(ValidationError):
        sources.review(**(review | {"reason": " "}))
    checked = sources.review(**review)
    assert checked == sources.review(**review) and ready(source)
    assert checked.patient_id == other_patient.pk and checked.move_id
    assert checked.source == source and checked.source.patient_id == patient.pk
    with pytest.raises(ValidationError):
        sources.review(**(review | {"reason": "Another reason"}))
    assert not read.history(supervisor, sent.case_id, sent.pk).rows[0].needs_review
    with pytest.raises(ValidationError):
        sources.upload(**newer)
    patient.refresh_from_db()
    move_patient(supervisor, sent.case_id, patient)
    assert not ready(source)
    with pytest.raises(ValidationError):
        sources.review(**review)
    again = sources.review(**action(supervisor, sent, "review"))
    assert again.move_id != checked.move_id and ready(source)
    assert SourceReview.objects.count() == 2
    immediate()


def test_replacement_and_supervised_withdrawal_never_restore_a_previous_original(
    sent, supervisor, viewer_accessioner, client
):
    first = sources.upload(**intake(supervisor, sent))
    old = action(supervisor, sent)
    newest = sources.upload(**intake(viewer_accessioner, sent, SECOND, report_number="0002"))
    assert newest.sequence == 2 and ready(newest) and not ready(first)
    with pytest.raises(ValidationError):
        sources.withdraw(**old)
    fields = action(supervisor, sent)
    for invalid in ({"source_id": first.pk}, {"reason": " "}, {"token": "wrong"}):
        with pytest.raises(ValidationError):
            sources.withdraw(**(fields | invalid))
    with pytest.raises(PermissionDenied):
        sources.withdraw(**(fields | {"actor": viewer_accessioner}))
    withdrawal = sources.withdraw(**fields)
    assert sources.withdraw(**fields) == withdrawal
    with pytest.raises(ValidationError):
        sources.withdraw(**(fields | {"reason": "Changed"}))
    immediate()
    assert not ready(newest) and not ready(first)
    assert (
        Source.objects.count() == Attachment.objects.count() == AttachmentBlob.objects.count() == 2
    )
    active = read.history(viewer_accessioner, sent.case_id, sent.pk)
    assert [r.pk for r in active.rows] == [newest.pk, first.pk]
    withdrawn, historical = active.rows
    assert historical.can_read and not historical.current and not historical.withdrawn_at
    assert not withdrawn.can_read and withdrawn.attachment_id is None and withdrawn.current
    assert withdrawn.withdrawn_at == withdrawal.recorded_at
    assert withdrawn.withdrawal_reason == fields["reason"]
    assert not withdrawn.withdraw_token and not withdrawn.review_token
    private = read.history(supervisor, sent.case_id, sent.pk).rows[0]
    assert private.can_read and private.attachment_id
    for user in (viewer_accessioner, supervisor):
        client.force_login(user)
        assert (
            client.get(reverse("attachments:download", args=[historical.attachment_id])).content
            == PDF
        )
        url = reverse("attachments:download", args=[private.attachment_id])
        if user == supervisor:
            assert client.get(url).content == SECOND
            assert (
                read.reveal_number(reveal_request(user), sent.case_id, sent.pk, newest.pk) == "0002"
            )
        else:
            assert client.get(url).status_code == 403
            with pytest.raises(PermissionDenied):
                read.reveal_number(reveal_request(user), sent.case_id, sent.pk, newest.pk)
    assert AccessRecord.objects.filter(kind=AccessKind.FILE).count() == 3
    assert not requests.detail(supervisor, sent.case_id, sent.pk).void_token
    audits = list(
        AuditEvent.objects.filter(
            action__in=("attachment.withdrawn", "referrals.source_withdrawal")
        ).values()
    )
    assert len(audits) == 2 and hashlib.sha256(SECOND).hexdigest() not in str(audits)
    assert all("size" not in a["after"] and "content_type" not in a["after"] for a in audits)
    sources.withdraw(**action(supervisor, sent, index=1))
    assert SourceWithdrawal.objects.count() == 2
    immediate()


def test_generic_actions_cannot_bypass_source_review(
    sent, supervisor, viewer_accessioner, billing, client, make_user, clinic, another_case
):
    source = sources.upload(**intake(supervisor, sent))
    file = Attachment.objects.get()
    owner = owners.kind_of("referrals.source")
    assert owner.patient_information and owner.patient_grant is None
    row = owner.readable(supervisor).get()
    assert owner.page_url(row, supervisor) == reverse("cases:detail", args=[sent.case_id])
    assert sent.case.number in owner.display_name(row)
    assert not owner.readable(billing).exists()
    assert not owner.attachable(supervisor, source)
    with pytest.raises(ValidationError):
        files.attach(actor=supervisor, owner=source, files=[inspect_bytes(NAME, PDF)])
    for shown in (None, action(supervisor, sent)["token"], object()):
        with pytest.raises(ValidationError):
            files.withdraw_attachment(
                actor=supervisor, attachment_id=file.pk, reason="Refused", shown=shown
            )
    with pytest.raises(Attachment.DoesNotExist):
        files.readable_attachment(supervisor, file.pk)
    with pytest.raises(Attachment.DoesNotExist):
        files.file_read(file)
    file.owner_type = "cases.case"
    with pytest.raises(Attachment.DoesNotExist):
        files.file_bytes(file)
    file.refresh_from_db()
    assert not file.is_withdrawn and not SourceWithdrawal.objects.exists()
    with pytest.raises(Source.DoesNotExist):
        read.reveal_number(reveal_request(supervisor), another_case.pk, sent.pk, source.pk)
    with pytest.raises(Dispatch.DoesNotExist):
        read.history(supervisor, another_case.pk, sent.pk)
    url = reverse("attachments:download", args=[file.pk])
    for refused in (
        billing,
        make_user("portal-source", client=clinic),
        make_user("without-role", grant=True),
    ):
        req = reveal_request(refused)
        with pytest.raises(PermissionDenied):
            read.reveal_number(req, sent.case_id, sent.pk, source.pk)
        assert not access.noted(req)
        with pytest.raises((PermissionDenied, Attachment.DoesNotExist)):
            files.downloadable_attachment(refused, file.pk)
        client.force_login(refused)
        assert client.get(url).status_code in (403, 404)
    client.force_login(viewer_accessioner)
    owners.unregister("referrals.source")
    try:
        assert client.get(url).status_code == 404
        with pytest.raises(Attachment.DoesNotExist):
            read.reveal_number(reveal_request(supervisor), sent.case_id, sent.pk, source.pk)
    finally:
        from referrals.source_files import register_sources

        register_sources()
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    response = client.get(url)
    assert response.status_code == 200 and response.content == PDF
    assert response["Content-Type"] == "application/pdf" and "no-store" in response["Cache-Control"]
    assert response["Content-Disposition"] == f'attachment; filename="attachment-{file.pk}.pdf"'
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response["Content-Security-Policy"]
    record = AccessRecord.objects.get(kind=AccessKind.FILE)
    assert record.object_type == "attachments.attachment" and record.object_id == str(file.pk)
    assert (
        record.patient_at_read_id == source.patient_id
        and record.account_id == viewer_accessioner.pk
    )
    assert record.capacity == AccessCapacity.LABORATORY and not record.emergency_use_id


@pytest.mark.confirmation
def test_unconfirmed_reads_never_load_the_private_value(sent, supervisor, client):
    source = sources.upload(**intake(supervisor, sent))
    file = Attachment.objects.get()
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    client.force_login(supervisor)
    req = reveal_request(supervisor)
    with CaptureQueriesContext(connection) as queries:
        assert read.reveal_number(req, sent.case_id, sent.pk, source.pk) is None
        response = client.get(reverse("attachments:download", args=[file.pk]))
    assert response.status_code == 302 and reverse("account-confirm-reveal") in response.url
    assert not access.noted(req) and not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    assert not any("attachmentblob" in q["sql"] or "report_number" in q["sql"] for q in queries)
    assert NAME not in response.url and NUMBER.strip() not in response.url


@pytest.mark.parametrize("operation", [dispatch.cancel, dispatch.void])
@pytest.mark.parametrize("first", [True, False])
def test_original_and_terminal_dispatch_decisions_are_exclusive(sent, supervisor, operation, first):
    args = intake(supervisor, sent)
    change = decision(supervisor, sent, operation.__name__)
    if first:
        sources.upload(**args)
        with pytest.raises(ValidationError):
            operation(**change)
        sources.withdraw(**action(supervisor, sent))
        with pytest.raises(ValidationError):
            operation(**change)
        assert requests.reportable().get() == sent
    else:
        operation(**change)
        with pytest.raises(ValidationError):
            sources.upload(**args)
        assert (
            not read.history(supervisor, sent.case_id, sent.pk).token
            and not Source.objects.exists()
        )
    immediate()


def test_cancelled_case_is_history_only(sent, inside, supervisor, client):
    source = sources.upload(**intake(supervisor, sent))
    returns.scan(**scanning(supervisor, sent, inside))
    withdrawal = action(supervisor, sent)
    replacement = intake(supervisor, sent, SECOND)
    issued.cancel_case(actor=supervisor, case_id=sent.case_id, reason="Synthetic duplicate.")
    for operation, payload in ((sources.upload, replacement), (sources.withdraw, withdrawal)):
        with pytest.raises(ValidationError):
            operation(**payload)
    history = read.history(supervisor, sent.case_id, sent.pk)
    assert not history.can_upload and not history.token
    assert not history.rows[0].withdraw_token and not ready(source)
    assert (
        read.reveal_number(reveal_request(supervisor), sent.case_id, sent.pk, source.pk) == NUMBER
    )
    client.force_login(supervisor)
    assert (
        client.get(reverse("attachments:download", args=[history.rows[0].attachment_id])).content
        == PDF
    )
    immediate()


def test_corrections_to_metadata_and_restoring_a_withdrawn_file(
    sent,
    supervisor,
    viewer_accessioner,
    outside,
):
    place = location(supervisor, "SECOND", "external")
    other = directory.create_laboratory(
        actor=supervisor,
        code="ALT",
        name="Example performing laboratory",
        address="Exampleland",
        location_revision_id=place.revisions.get().pk,
    ).revisions.get()
    first = sources.upload(**intake(viewer_accessioner, sent))
    corrected_fields = intake(
        viewer_accessioner, sent, report_number="0012", reason="Example line\r\nCorrect number"
    )
    second = sources.upload(**corrected_fields)
    assert second.reason == "Example line\nCorrect number"
    assert sources.upload(**(corrected_fields | {"reason": second.reason})) == second
    locations = [other.pk, outside.pk]
    third = sources.upload(
        **intake(
            viewer_accessioner,
            sent,
            report_number="0012",
            laboratory_revision_ids=locations,
        )
    )
    with pytest.raises(ValidationError):
        sources.upload(
            **intake(
                supervisor,
                sent,
                report_number="0012",
                laboratory_revision_ids=locations[::-1],
            )
        )
    assert [s.sequence for s in (first, second, third)] == [1, 2, 3]
    assert list(third.locations.values_list("laboratory_revision_id", flat=True)) == locations
    withdrawal = action(supervisor, sent) | {"reason": "Example\r\nWrong copy"}
    decision = sources.withdraw(**withdrawal)
    assert sources.withdraw(**(withdrawal | {"reason": "Example\nWrong copy"})) == decision
    assert not ready(third)
    for user in (viewer_accessioner, supervisor):
        fields = intake(user, sent, report_number="0012", laboratory_revision_ids=locations)
        if user == supervisor:
            restored = sources.upload(**fields)
            assert ready(restored) and restored.sequence == 4
        else:
            with pytest.raises(ValidationError):
                sources.upload(**fields)
    assert Attachment.objects.filter(withdrawn_at__isnull=False).count() == 1
    assert Attachment.objects.count() == 4
    assert all(bytes(row.data) == PDF for row in AttachmentBlob.objects.all())
    assert read.reveal_number(reveal_request(supervisor), sent.case_id, sent.pk, first.pk) == NUMBER
    immediate()


@pytest.mark.usefixtures("renderer")
@pytest.mark.parametrize("initial", [True, False])
def test_receipt_before_or_after_signature_keeps_the_first_issue(
    slide_case,
    outside,
    supervisor,
    signer,
    viewer_signer,
    initial,
    another_case,
):
    case, slide = slide_case
    sent = dispatch.send(**sending(supervisor, case, outside, slide))
    if initial:
        source = sources.upload(**intake(supervisor, sent))
        assert not read.for_release(viewer_signer, case.pk, source.pk)
    stale = intake(supervisor, sent, SECOND if initial else PDF)
    sign(signer, case)
    version = ReportVersion.objects.get()
    frozen = version.content_sha256, version.file.pdf_sha256
    with pytest.raises(ValidationError):
        sources.upload(**stale)
    if not initial:
        source = sources.upload(**intake(supervisor, sent))
    assert source.target_id == (None if initial else version.pk)
    for actor in (signer, supervisor):
        with pytest.raises(PermissionDenied):
            read.for_release(actor, case.pk, source.pk)
    assert not read.for_release(viewer_signer, another_case.pk, source.pk)
    release = read.for_release(viewer_signer, case.pk, source.pk)
    assert release == read.for_release(viewer_signer, case.pk, source.pk, lock=True)
    assert release.pk == source.pk and release.test == sent.revisions.get().test
    assert release.dispatch_revision_id == source.dispatch_revision_id
    assert release.locations[0].address == outside.address and release.binding
    assert NUMBER.strip() not in str(release) and hashlib.sha256(PDF).hexdigest() not in str(
        release
    )
    revised = dispatch.correct(**correction(supervisor, sent, test="Updated example request"))
    changed = read.for_release(viewer_signer, case.pk, source.pk)
    assert changed.dispatch_revision_id == revised.pk and changed.test == revised.test
    assert release.binding != changed.binding
    current = sources.upload(**intake(supervisor, sent, SECOND))
    assert not read.for_release(viewer_signer, case.pk, source.pk)
    assert read.for_release(viewer_signer, case.pk, current.pk, lock=True)
    sources.withdraw(**action(supervisor, sent))
    assert not read.for_release(viewer_signer, case.pk, current.pk)
    assert not read.for_release(viewer_signer, case.pk, source.pk)
    version = ReportVersion.objects.get()
    assert (version.content_sha256, version.file.pdf_sha256) == frozen
    immediate()


@pytest.mark.usefixtures("renderer")
@pytest.mark.parametrize("damaged", [b"short", SECOND])
def test_changed_bytes_cannot_be_downloaded_or_released(
    slide_case,
    supervisor,
    outside,
    signer,
    viewer_signer,
    client,
    damaged,
):
    case, slide = slide_case
    sent = dispatch.send(**sending(supervisor, case, outside, slide))
    source = sources.upload(**intake(supervisor, sent))
    sign(signer, case)
    file = Attachment.objects.get()
    immediate()
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE attachments_attachmentblob DISABLE TRIGGER USER")
        cursor.execute(
            "UPDATE attachments_attachmentblob SET data = %s WHERE attachment_id = %s",
            [damaged, file.pk],
        )
        immediate()
        cursor.execute("ALTER TABLE attachments_attachmentblob ENABLE TRIGGER USER")
    client.force_login(supervisor)
    response = client.get(reverse("attachments:download", args=[file.pk]))
    assert response.status_code == 404 and damaged not in response.content
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()
    assert not read.for_release(viewer_signer, case.pk, source.pk)
    assert not read.for_release(viewer_signer, case.pk, source.pk, lock=True)


@pytest.mark.parametrize("fault", ["audit", "file", "withdraw"])
def test_no_partial_change_if_recording_fails(sent, supervisor, monkeypatch, fault):
    def stop(**kwargs):
        raise RuntimeError("Unavailable")

    if fault == "withdraw":
        sources.upload(**intake(supervisor, sent))
        monkeypatch.setattr(files, "record_event", stop)
        with pytest.raises(RuntimeError):
            sources.withdraw(**action(supervisor, sent))
        assert not Attachment.objects.get().withdrawn_at and not SourceWithdrawal.objects.exists()
        assert not AuditEvent.objects.filter(action="referrals.source_withdrawal").exists()
    else:
        monkeypatch.setattr(files if fault == "file" else sources, "record_event", stop)
        with pytest.raises(RuntimeError):
            sources.upload(**intake(supervisor, sent))
        assert not Source.objects.exists() and not SourceLocation.objects.exists()
        assert not Attachment.objects.exists() and not AttachmentBlob.objects.exists()
        assert not AuditEvent.objects.filter(action="attachment.added").exists()
    immediate()


def test_deliberate_correction_back_to_superseded_metadata(sent, supervisor, viewer_accessioner):
    initial = sources.upload(**intake(supervisor, sent))
    changed = sources.upload(**intake(viewer_accessioner, sent, report_number="Example changed"))
    assert ready(changed) and not ready(initial)
    args = intake(viewer_accessioner, sent, reason="Recorded metadata corrected again.")
    with pytest.raises(ValidationError):
        sources.upload(**(args | {"reason": ""}))
    restored = sources.upload(**args)
    assert restored.sequence == 3 and ready(restored) and not ready(initial) and not ready(changed)
    assert sources.upload(**args) == restored
    with pytest.raises(ValidationError):
        sources.upload(**intake(supervisor, sent))
    immediate()


@pytest.mark.urls("attachments.tests.withdraw_urls")
def test_generic_withdrawal_page_cannot_open_a_private_original(
    sent,
    supervisor,
    client,
):
    source = sources.upload(**intake(supervisor, sent))
    file = Attachment.objects.get()
    url = reverse("file-withdraw", args=[file.pk])
    client.force_login(supervisor)
    assert client.get(url).status_code == 404
    assert client.post(url, {"reason": "Unreviewed"}).status_code == 404
    assert ready(source) and not SourceWithdrawal.objects.exists()
    assert not AuditEvent.objects.filter(action="attachment.withdrawn").exists()


def test_active_emergency_use_cannot_open_outside_originals(
    sent,
    supervisor,
    client,
    grant_emergency,
    make_use,
    accessioner,
):
    from emergency.access import use_in_force

    source = sources.upload(**intake(supervisor, sent))
    grant_emergency(accessioner)
    use = make_use(accessioner, sent.case)
    assert use_in_force(accessioner, sent.case_id).pk == use.pk
    file = Attachment.objects.get()
    client.force_login(accessioner)
    assert client.get(reverse("attachments:download", args=[file.pk])).status_code == 404
    with pytest.raises(PermissionDenied):
        read.reveal_number(reveal_request(accessioner), sent.case_id, sent.pk, source.pk)
    assert not read.history(accessioner, sent.case_id, sent.pk).token
    assert not AccessRecord.objects.filter(kind__in=(AccessKind.FILE, AccessKind.REVEALED)).exists()


def test_expired_direct_grant_stops_every_private_path(sent, supervisor, client):
    from accounts.roles import PATIENT_CAPABILITY

    source = sources.upload(**intake(supervisor, sent))
    withdrawal = action(supervisor, sent)
    grant = supervisor.user_permissions.get(codename=PATIENT_CAPABILITY)
    CapabilityEnd.objects.create(
        user=supervisor, permission=grant, ends_at=timezone.now() - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        sources.withdraw(**withdrawal)
    with pytest.raises(PermissionDenied):
        read.reveal_number(reveal_request(supervisor), sent.case_id, sent.pk, source.pk)
    client.force_login(supervisor)
    file = Attachment.objects.get()
    assert client.get(reverse("attachments:download", args=[file.pk])).status_code == 404
    page = read.history(supervisor, sent.case_id, sent.pk)
    assert not page.rows[0].can_read and not page.rows[0].withdraw_token and not page.token
    assert not SourceWithdrawal.objects.exists() and not file.is_withdrawn


def test_recheck_intake_after_move_even_before_the_first_original(sent, supervisor, other_patient):
    old_patient = sent.case.patient_id
    stale = intake(supervisor, sent)
    move_patient(supervisor, sent.case_id, other_patient)
    with pytest.raises(ValidationError):
        sources.upload(**stale)
    fields = intake(supervisor, sent)
    assert fields["patient_confirmed"]
    with pytest.raises(ValidationError):
        sources.upload(**(fields | {"patient_confirmed": False}))
    source = sources.upload(**fields)
    assert source.patient_id == other_patient.pk and source.patient_confirmed and ready(source)
    assert source.dispatch_revision.patient_id == old_patient
    immediate()


def test_history_queries_are_bounded_as_originals_accumulate(sent, supervisor):
    def history_cost():
        with CaptureQueriesContext(connection) as captured:
            page = read.history(supervisor, sent.case_id, sent.pk)
            assert all(row.actor and row.locations for row in page.rows)
        private = ("attachmentblob", "report_number", "sha256", "password", "birth_date")
        assert [field for field in private if field in str(list(captured))] == []
        return len(captured)

    sources.upload(**intake(supervisor, sent))
    initial = history_cost()
    for index in range(5):
        sources.upload(**intake(supervisor, sent, report_number=f"000{index}"))
    sources.withdraw(**action(supervisor, sent, index=3))
    assert history_cost() == initial
