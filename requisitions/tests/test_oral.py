"""Written authorizations belong to one request. Follow-up continues after sign-out."""

from datetime import date, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from attachments import services as files
from attachments.models import Attachment, AttachmentBlob
from attachments.services import attach, withdraw_attachment
from cases.services import attach_files
from cases.tests.issued import cancel_case, move_case
from core.models import AccessKind, AccessRecord, AuditEvent
from patients.services import create_patient
from reports.tests.conftest import sign
from reports.tests.test_pages import stored_checksums
from requisitions import selectors, services
from requisitions.models import Contact, OralRequest

from .helpers import authorizing, contact, decided, oral, raised

pytestmark = pytest.mark.django_db


def test_request_and_efforts_are_separate_from_the_authorization(
    case, another_case, accessioner, supervisor, participant, billing
):
    at = case.received_at - timedelta(days=5)
    for changes in ({"reason": " "}, {"requested_at": timezone.now() + timedelta(days=1)}):
        with pytest.raises(ValidationError):
            oral(accessioner, case, **changes)
    with pytest.raises(PermissionDenied):
        oral(billing, case)
    request = oral(accessioner, case, requested_at=at)
    with pytest.raises(ValidationError):
        oral(accessioner, case)
    other = oral(supervisor, another_case)
    with pytest.raises(ValidationError):
        contact(accessioner, request, participant, occurred_at=at - timedelta(seconds=1))
    with pytest.raises(ValidationError):
        contact(accessioner, request, participant, result="confirmed")
    attempt = contact(accessioner, request, occurred_at=at + timedelta(days=2))
    stale = authorizing(accessioner, request)
    contact(supervisor, request, participant)
    assert selectors.oral_requests(accessioner).count() == 2
    with pytest.raises(ValidationError):
        services.attach_authorization(**stale)
    with pytest.raises(ValidationError):
        services.attach_authorization(
            **{**authorizing(accessioner, request), "oral_request_id": other.pk}
        )
    with pytest.raises(ValidationError):
        services.attach_authorization(**{**authorizing(accessioner, request), "files": []})
    with pytest.raises(PermissionDenied):
        attach(actor=billing, owner=request, files=stale["files"])
    with pytest.raises(DatabaseError), transaction.atomic():
        OralRequest.objects.filter(pk=request.pk).update(reason="Erase correction")
    assert not Attachment.objects.exists()
    attach_files(actor=accessioner, case_id=case.pk, files=stale["files"])
    services.attach_authorization(**authorizing(supervisor, other))
    assert selectors.oral_requests(accessioner).get() == request
    history = selectors.case_oral_request(supervisor, case.pk)
    assert history["requested_at"] == at
    assert not history["files"] and not history["authorized"]
    assert history["contacts"][0]["occurred_at"] == attempt.occurred_at
    assert history["contacts"][1]["client_name"] == participant.name
    assert Contact.objects.count() == 2


def test_signed_request_and_administrative_followup_leave_the_release_unchanged(
    drafted, accessioner, supervisor, reason, participant, signer, renderer
):
    request = oral(accessioner, drafted)
    admin = raised(accessioner, drafted, reason, holding=False)
    sign(signer, drafted)
    frozen = stored_checksums()
    assert selectors.open_deficiencies(accessioner).get() == admin
    assert selectors.oral_requests(accessioner).get() == request
    with pytest.raises(ValidationError):
        raised(accessioner, drafted, reason)
    with pytest.raises(ValidationError):
        decided(accessioner, admin, "reject")
    contact(accessioner, admin, participant)
    decided(accessioner, admin)
    assert not selectors.open_deficiencies(accessioner).exists()
    contact(accessioner, request, participant)
    args = authorizing(supervisor, request)
    (file,) = services.attach_authorization(**args)
    assert not selectors.oral_requests(accessioner).exists()
    assert selectors.oral_requests(accessioner, pending=False).get().authorized
    assert file.owner_type == selectors.AUTHORIZATIONS and file.owner_id == str(request.pk)
    stale = authorizing(supervisor, request)
    withdraw_attachment(actor=supervisor, attachment_id=file.pk, reason="Wrong file")
    assert selectors.oral_requests(accessioner).get() == request
    with pytest.raises(ValidationError):
        services.attach_authorization(**stale)
    services.attach_authorization(**authorizing(accessioner, request))
    history = selectors.case_oral_request(supervisor, drafted.pk)
    assert len(history["files"]) == 2 and history["authorized"]
    assert "invented-authorization" not in str(history)
    assert "invented-authorization" not in str(list(AuditEvent.objects.values("after")))
    assert stored_checksums() == frozen


def test_inactive_supervisor_cannot_withdraw_with_an_earlier_account_read(
    case, accessioner, supervisor
):
    request = oral(accessioner, case)
    (file,) = services.attach_authorization(**authorizing(accessioner, request))
    current = User.objects.get(pk=supervisor.pk)
    current.is_active = False
    current.save(update_fields=["is_active"])
    assert supervisor.is_active
    with pytest.raises(PermissionDenied):
        withdraw_attachment(actor=supervisor, attachment_id=file.pk, reason="Wrong file")
    file.refresh_from_db()
    assert file.withdrawn_at is None and file.withdrawn_by_id is None
    assert not selectors.oral_requests(accessioner).exists()
    assert not AuditEvent.objects.filter(action="attachment.withdrawn").exists()


def test_authorization_download_needs_explicit_access_and_records_the_read(
    client,
    case,
    accessioner,
    viewer_accessioner,
    make_user,
    clinic,
    female,
    supervisor,
    monkeypatch,
    django_assert_num_queries,
):
    request = oral(accessioner, case)
    (file,) = services.attach_authorization(**authorizing(accessioner, request))
    url = reverse("attachments:download", args=[file.pk])
    access = AccessRecord.objects.filter(
        kind=AccessKind.FILE, object_type=Attachment._meta.label_lower, object_id=str(file.pk)
    )
    for account in (accessioner, make_user("portal-authorization", client=clinic)):
        client.force_login(account)
        assert client.get(url).status_code == 404
    assert not access.exists()
    client.force_login(viewer_accessioner)
    other = create_patient(
        actor=supervisor,
        sex=female,
        family_name="Zzmoved",
        given_names="Qqmoved",
        birth_date=date(1984, 4, 4),
    )

    def read_then_move(attachment):
        with django_assert_num_queries(1):
            reading = files.file_read(attachment)
        # A move after the statement that read the bytes must not reattribute this read.
        move_case(actor=supervisor, case_id=case.pk, to_patient=other.pk, reason="Corrected match.")
        return reading

    monkeypatch.setattr("attachments.views.file_read", read_then_move)
    response = client.get(url)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert response.content == b"synthetic authorization"
    record = access.get()
    assert record.account == viewer_accessioner
    assert record.patient_at_read_id == case.patient_id
    case.refresh_from_db()
    assert case.patient_id == other.pk


def test_cancelled_request_keeps_history_without_actionable_files(case, accessioner, supervisor):
    request = oral(accessioner, case)
    (file,) = services.attach_authorization(**authorizing(accessioner, request))
    open_form = authorizing(accessioner, request)
    cancel_case(actor=supervisor, case_id=case.pk, reason="Withdrawn")
    with pytest.raises(ValidationError):
        services.attach_authorization(**open_form)
    with pytest.raises(ValidationError):
        attach(actor=accessioner, owner=request, files=open_form["files"])
    with pytest.raises(ValidationError):
        withdraw_attachment(actor=supervisor, attachment_id=file.pk, reason="Wrong file")
    assert not selectors.oral_requests(supervisor, pending=False).exists()
    assert selectors.case_oral_request(supervisor, case.pk)["files"][0]["pk"] == file.pk


def test_failed_attachment_audit_rolls_back_file_and_pending_state(case, accessioner, monkeypatch):
    request = oral(accessioner, case)

    def fail(**kwargs):
        raise RuntimeError("Attachment audit unavailable")

    monkeypatch.setattr(files, "record_event", fail)
    with pytest.raises(RuntimeError):
        services.attach_authorization(**authorizing(accessioner, request))
    assert not Attachment.objects.exists() and not AttachmentBlob.objects.exists()
    assert selectors.oral_requests(accessioner).get() == request
