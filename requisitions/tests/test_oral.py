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

from .helpers import authorizing, contact, decided, oral, raised, withdrawing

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
    withdraw_attachment(**withdrawing(supervisor, request, file))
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
    withdrawal = withdrawing(supervisor, request, file)
    current = User.objects.get(pk=supervisor.pk)
    current.is_active = False
    current.save(update_fields=["is_active"])
    assert supervisor.is_active
    with pytest.raises(PermissionDenied):
        withdraw_attachment(**withdrawal)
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
    withdrawal = withdrawing(supervisor, request, file)
    cancel_case(actor=supervisor, case_id=case.pk, reason="Withdrawn")
    with pytest.raises(ValidationError):
        services.attach_authorization(**open_form)
    with pytest.raises(ValidationError):
        attach(actor=accessioner, owner=request, files=open_form["files"])
    with pytest.raises(ValidationError):
        withdraw_attachment(**withdrawal)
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


def test_withdrawal_evidence_binds_the_actor_request_and_file_only_for_authorizations(
    case, another_case, supervisor, accessioner, make_user
):
    request = oral(accessioner, case)
    other = oral(accessioner, another_case)
    upload = authorizing(accessioner, request)
    upload["files"] *= 2
    first, second = services.attach_authorization(**upload)
    (unrelated,) = services.attach_authorization(**authorizing(accessioner, other))
    (scan,) = attach_files(actor=accessioner, case_id=case.pk, files=upload["files"][:1])
    other_supervisor = make_user("second-supervisor", "supervisor", grant=True)
    args = withdrawing(supervisor, request, first)
    for changes in (
        {"shown": None},
        {"shown": "invalid"},
        {"shown": authorizing(supervisor, request)["shown"]},
        {"actor": other_supervisor},
        {"attachment_id": second.pk},
        {"attachment_id": unrelated.pk},
    ):
        with pytest.raises(ValidationError) as error:
            withdraw_attachment(**{**args, **changes})
        assert error.value.code == "changed"
    with pytest.raises(ValidationError):
        withdraw_attachment(**{**args, "attachment_id": scan.pk})
    with pytest.raises(ValidationError):
        withdraw_attachment(actor=supervisor, attachment_id=first.pk, reason="Missing evidence")
    assert not Attachment.objects.filter(withdrawn_at__isnull=False).exists()
    assert not AuditEvent.objects.filter(action="attachment.withdrawn").exists()

    # Existing owners still withdraw without this proof. Their changes leave it valid.
    withdraw_attachment(actor=supervisor, attachment_id=scan.pk, reason="Wrong scan.")
    withdraw_attachment(**args)
    assert set(Attachment.objects.filter(withdrawn_at__isnull=False)) == {scan, first}


def test_stale_withdrawal_redraws_the_patient_and_files_before_confirming_again(
    case, accessioner, supervisor, female, client, monkeypatch
):
    request = oral(accessioner, case)
    (file,) = services.attach_authorization(**authorizing(accessioner, request))
    other = create_patient(actor=supervisor, sex=female, family_name="Synthetic-Other")
    client.force_login(supervisor)
    url = reverse("requisitions:authorization-withdraw", args=[case.pk, request.pk, file.pk])
    opened = client.get(url)
    assert b"This is the last active authorization." in opened.content
    submitted = {
        "shown": opened.context["form"]["shown"].value(),
        "confirmed": "on",
        "reason": "A duplicate authorization.",
    }

    def changed_while_waiting(**kwargs):
        move_case(actor=supervisor, case_id=case.pk, to_patient=other.pk, reason="Corrected match.")
        services.attach_authorization(**authorizing(accessioner, request))
        return withdraw_attachment(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr("requisitions.views.withdraw_attachment", changed_while_waiting)
        response = client.post(url, submitted)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert b"This page is out of date" in response.content
    assert other.number.encode() in response.content and b"Synthetic-Other" not in response.content
    assert (
        b"Authorization 2" in response.content and b"invented-authorization" not in response.content
    )
    assert response.context["remaining"] == ["Authorization 2"]
    form = response.context["form"]
    assert form["shown"].value() != submitted["shown"] and not form["confirmed"].value()
    assert form["reason"].value() == submitted["reason"]
    assert (
        AccessRecord.objects.filter(
            kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
        )
        .order_by("pk")
        .last()
        .patient_at_read_id
        == other.pk
    )
    submitted.update(shown=form["shown"].value())
    unconfirmed = client.post(url, {**submitted, "confirmed": ""})
    assert unconfirmed.context["form"].errors["confirmed"]
    file.refresh_from_db()
    assert not file.is_withdrawn
    assert client.post(url, submitted).status_code == 302
    file.refresh_from_db()
    assert file.withdrawn_by == supervisor and file.withdrawal_reason == submitted["reason"]
    assert not selectors.oral_requests(accessioner).exists()


def test_missing_or_untrusted_evidence_and_an_invalid_reason_need_fresh_review(
    case, accessioner, supervisor, client
):
    request = oral(accessioner, case)
    (file,) = services.attach_authorization(**authorizing(accessioner, request))
    client.force_login(supervisor)
    url = reverse("requisitions:authorization-withdraw", args=[case.pk, request.pk, file.pk])
    missing = client.post(url, {"reason": "Duplicate page.", "confirmed": "on"})
    form = missing.context["form"]
    assert b"This page is out of date" in missing.content
    assert form["shown"].value() and not form["confirmed"].value()
    assert form["reason"].value() == "Duplicate page."
    services.attach_authorization(**authorizing(accessioner, request))
    invalid = client.post(url, {"shown": form["shown"].value(), "confirmed": "on", "reason": " "})
    redraw = invalid.context["form"]
    assert b"This page is out of date" in invalid.content and redraw.errors["reason"]
    assert redraw["shown"].value() != form["shown"].value() and not redraw["confirmed"].value()
    assert not AuditEvent.objects.filter(action="attachment.withdrawn").exists()


def test_replacing_another_file_and_losing_patient_access_each_prevent_withdrawal(
    case, accessioner, supervisor, client
):
    request = oral(accessioner, case)
    upload = authorizing(accessioner, request)
    upload["files"] *= 2
    selected, other = services.attach_authorization(**upload)
    old = withdrawing(supervisor, request, selected)
    withdraw_attachment(**withdrawing(supervisor, request, other))
    services.attach_authorization(**authorizing(accessioner, request))
    # The count is the same as before but a different file would now remain active.
    with pytest.raises(ValidationError) as error:
        withdraw_attachment(**old)
    assert error.value.code == "changed"
    current = withdrawing(supervisor, request, selected)
    supervisor.user_permissions.clear()
    with pytest.raises(Attachment.DoesNotExist):
        withdraw_attachment(**current)
    client.force_login(supervisor)
    url = reverse("requisitions:authorization-withdraw", args=[case.pk, request.pk, selected.pk])
    post = {"reason": current["reason"], "confirmed": "on", "shown": current["shown"]}
    assert client.get(url).status_code == client.post(url, post).status_code == 404
    selected.refresh_from_db()
    assert not selected.is_withdrawn
    assert AuditEvent.objects.filter(action="attachment.withdrawn").count() == 1
