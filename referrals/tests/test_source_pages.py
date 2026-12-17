"""Staff receipt and guarded reads of synthetic send-out originals."""

import hashlib
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.confirmation import PASSWORD_FIELD
from accounts.models import CapabilityEnd
from attachments.models import Attachment, AttachmentBlob
from attachments.tests.conftest import PDF
from cases.tests import issued
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule
from custody.tests.helpers import location
from emergency.tests.conftest import grant_emergency as grant_emergency
from emergency.tests.conftest import make_use as make_use
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from referrals import directory, dispatch, returns, sources
from referrals.models import Source, SourceReview, SourceWithdrawal
from reports.tests.conftest import PASSWORD, sign
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import decision, immediate, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside
from .test_sources import NAME, NUMBER, SECOND, action, intake
from .test_sources import sent as sent

pytestmark = pytest.mark.django_db
CHANGE = b"Original report review changed"


def url(name, shipment, source=None):
    args = [shipment.case_id, shipment.pk]
    if source is not None:
        args.append(source.pk)
    return reverse(f"referrals:source-{name}", args=args)


def upload_file(data=PDF, name=NAME):
    return SimpleUploadedFile(name, data)


def payload(sent, page, **updates):
    values = {
        "token": page.context["form"]["token"].value(),
        "report_number": NUMBER,
        "laboratory_codes": sent.laboratory_revision.code,
        "upload": upload_file(),
    }
    return values | updates


def private_free(response):
    assert "no-store" in response["Cache-Control"]
    body = response.content
    assert not any(
        value in body
        for value in (
            NAME.encode(),
            NUMBER.strip().encode(),
            b"%PDF-",
            b"original.pdf",
            hashlib.sha256(PDF).hexdigest().encode(),
            b"data-vr-keep=",
        )
    )


def history_reads():
    return AccessRecord.objects.filter(kind=AccessKind.HISTORY, object_type="cases.case")


def test_receive_exact_report_and_order_with_bounded_history(
    client, sent, viewer_accessioner, supervisor, billing
):
    branch = location(supervisor, "EXAMP-BRANCH", "external")
    lab = directory.create_laboratory(
        actor=supervisor,
        code="EXAMP-ALT",
        name="Example other laboratory",
        address="8 Synthetic Road\nExample Region",
        location_revision_id=branch.revisions.get().pk,
    ).revisions.get()
    client.force_login(viewer_accessioner)
    records = url("history", sent)
    detail = reverse("referrals:dispatch-detail", args=[sent.case_id, sent.pk])
    assert records.encode() in client.get(detail).content
    before = history_reads().count()
    response = client.get(records)
    assert b"No original reports received" in response.content
    assert url("upload", sent).encode() in response.content
    private_free(response)
    assert history_reads().count() == before + 1
    assert history_reads().latest("pk").patient_at_read_id == sent.case.patient_id
    receive = url("upload", sent)
    form = client.get(receive)
    assert b"multipart/form-data" in form.content and b"data-vr-file-name" not in form.content
    private_free(form)
    data = payload(sent, form, laboratory_codes=f"{lab.code}\r\n{sent.laboratory_revision.code}")
    assert client.post(receive, data).url == records
    assert client.post(receive, data | {"upload": upload_file()}).url == records
    immediate()
    source = Source.objects.with_number().get()
    assert source.report_number == NUMBER and source.actor == viewer_accessioner
    assert list(source.locations.values_list("laboratory_revision_id", flat=True)) == [
        lab.pk,
        sent.laboratory_revision_id,
    ]
    assert bytes(AttachmentBlob.objects.get().data) == PDF
    assert AuditEvent.objects.get(action="referrals.source").after == {
        "case": sent.case_id,
        "dispatch": sent.pk,
        "source": source.pk,
        "sequence": 1,
    }

    client.force_login(billing)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(records)
    private_free(response)
    assert b"Original 1" in response.content and b"Example other laboratory" in response.content
    assert b"8 Synthetic Road" in response.content
    assert receive.encode() not in response.content
    file = Attachment.objects.get()
    assert reverse("attachments:download", args=[file.pk]).encode() not in response.content
    assert url("reveal", sent, source).encode() not in response.content
    assert not any(
        secret in str(list(queries)).lower()
        for secret in ("report_number", "sha256", "attachmentblob")
    )


@pytest.mark.parametrize(
    "bad", ["multiple", "extra", "extension", "bytes", "missing", "number", "codes"]
)
def test_invalid_receipt_never_echoes_private_values(client, sent, supervisor, bad):
    client.force_login(supervisor)
    receive = url("upload", sent)
    data = payload(sent, client.get(receive))
    changes = {
        "multiple": {"upload": [upload_file(), upload_file()]},
        "extra": {"another_file": upload_file()},
        "extension": {"upload": upload_file(name=f"{NAME}.txt")},
        "bytes": {"upload": upload_file(b"invalid-file-bytes")},
        "missing": {"upload": None},
        "number": {"report_number": f"{NUMBER}!" * 80},
        "codes": {"laboratory_codes": "UNAVAILABLE"},
    }[bad]
    data.update(changes)
    if data["upload"] is None:
        del data["upload"]
    before = history_reads().count()
    response = client.post(receive, data)
    assert response.status_code == 200 and response.context["form"].errors
    assert history_reads().count() == before + 1
    private_free(response)
    assert b"invalid-file-bytes" not in response.content
    assert not Source.objects.exists() and not Attachment.objects.exists()
    assert not AuditEvent.objects.filter(action="referrals.source").exists()


def test_changed_lab_revision_cannot_silently_update_receipt(client, sent, supervisor):
    client.force_login(supervisor)
    receive = url("upload", sent)
    form = client.get(receive)
    lab = sent.laboratory_revision
    directory.update_laboratory(
        actor=supervisor,
        laboratory_id=lab.laboratory_id,
        expected_revision=lab.revision,
        name=lab.name,
        address="Another synthetic address",
        location_revision_id=lab.location_revision_id,
        is_active=True,
        reason="The invented laboratory moved.",
    )
    response = client.post(receive, payload(sent, form))
    assert response.status_code == 200 and CHANGE in response.content
    assert b"Reload this form" in response.content and not Source.objects.exists()
    assert response.context["form"]["token"].value() == form.context["form"]["token"].value()
    private_free(response)
    refreshed = client.get(receive)
    assert b"Another synthetic address" in refreshed.content
    assert client.post(receive, payload(sent, refreshed)).status_code == 302
    assert Source.objects.get().locations.get().laboratory_revision_id != lab.pk
    immediate()


@pytest.mark.confirmation
def test_reveal_confirmation_download_and_original_patient_after_move(
    client, sent, supervisor, other_patient
):
    source = sources.upload(**intake(supervisor, sent))
    move(supervisor, sent.case_id, other_patient)
    reveal = url("reveal", sent, source)
    download = reverse("attachments:download", args=[Attachment.objects.get().pk])
    back = url("history", sent)
    RevealConfirmationRule.objects.update_or_create(pk=1, defaults={"first_reveal": True})
    client.force_login(supervisor)
    assert client.get(reveal).status_code == 405
    with CaptureQueriesContext(connection) as queries:
        waiting = client.post(reveal)
        file_waiting = client.get(download, HTTP_REFERER=back)
    assert waiting.status_code == file_waiting.status_code == 302
    assert waiting.url == file_waiting.url
    assert not any("attachmentblob" in q["sql"] or "report_number" in q["sql"] for q in queries)
    assert not AccessRecord.objects.filter(kind__in=[AccessKind.REVEALED, AccessKind.FILE]).exists()
    answer = client.post(
        reverse("account-confirm-reveal"), {PASSWORD_FIELD: PASSWORD, "next": back}
    )
    assert answer.url == back
    number = client.post(reveal)
    assert number.status_code == 200 and NUMBER.encode() in number.content
    assert "no-store" in number["Cache-Control"]
    file = client.get(download)
    assert file.status_code == 200 and file.content == PDF
    assert "no-store" in file["Cache-Control"] and "sandbox" in file["Content-Security-Policy"]
    notes = AccessRecord.objects.filter(kind__in=[AccessKind.REVEALED, AccessKind.FILE])
    assert notes.count() == 2 and not history_reads().exists()
    assert all(
        note.account_id == supervisor.pk
        and note.capacity == AccessCapacity.LABORATORY
        and note.patient_at_read_id == source.patient_id != other_patient.pk
        and not note.emergency_use_id
        for note in notes
    )
    immediate()


def test_review_withdraw_and_reasoned_reentry(
    client, sent, supervisor, viewer_accessioner, other_patient
):
    first = sources.upload(**intake(supervisor, sent))
    client.force_login(viewer_accessioner)
    receive = url("upload", sent)
    before_move = client.get(receive)
    move(supervisor, sent.case_id, other_patient)
    stale = client.post(receive, payload(sent, before_move, reason="Reissued original."))
    assert CHANGE in stale.content and b"Reissued original." in stale.content
    private_free(stale)
    review = url("review", sent, first)
    shown = client.get(review)
    review_data = {"token": shown.context["form"]["token"].value(), "reason": "Reviewed\r\n" * 110}
    unconfirmed = client.post(review, review_data)
    assert b"This field is required." in unconfirmed.content and not SourceReview.objects.exists()
    assert client.post(review, review_data | {"reviewed": "on"}).status_code == 302
    assert "\r" not in SourceReview.objects.get().reason
    number = "  00021-X  "
    new_data = payload(sent, client.get(receive), report_number=number, reason="Corrected number.")
    assert client.post(receive, new_data).status_code == 200  # Check the moved patient.
    assert (
        client.post(
            receive, new_data | {"patient_confirmed": "on", "upload": upload_file()}
        ).status_code
        == 302
    )
    latest = Source.objects.get(sequence=2)
    history = client.get(url("history", sent))
    assert b"Superseded" in history.content and b"Reviewed after patient move" in history.content
    withdraw = url("withdraw", sent, latest)
    assert client.get(withdraw).status_code == 403
    client.force_login(supervisor)
    shown = client.get(withdraw)
    assert (
        client.post(
            withdraw, {"token": shown.context["form"]["token"].value(), "reason": "Wrong receipt."}
        ).status_code
        == 302
    )
    current_history = client.get(url("history", sent))
    assert b"The latest original was withdrawn." in current_history.content
    assert b"Wrong receipt." in current_history.content
    assert SourceWithdrawal.objects.get().source_id == latest.pk
    client.force_login(viewer_accessioner)
    refused = client.post(
        receive,
        payload(sent, client.get(receive), reason="Restore original.", patient_confirmed="on"),
    )
    assert refused.status_code == 200 and Source.objects.count() == 2
    assert client.post(url("reveal", sent, latest)).status_code in (403, 404)
    client.force_login(supervisor)
    restore = client.post(
        receive,
        payload(sent, client.get(receive), reason="Restore original.", patient_confirmed="on"),
    )
    assert restore.status_code == 302 and Source.objects.count() == 3
    assert list(Source.objects.order_by("sequence").values_list("sequence", flat=True)) == [1, 2, 3]
    assert SourceWithdrawal.objects.count() == 1
    immediate()


def test_expired_grant_portal_emergency_and_viewer_only(
    client,
    sent,
    supervisor,
    viewer_signer,
    viewer_accessioner,
    accessioner,
    make_user,
    clinic,
    grant_emergency,
    make_use,
):
    source = sources.upload(**intake(supervisor, sent))
    file = reverse("attachments:download", args=[Attachment.objects.get().pk])
    reveal = url("reveal", sent, source)
    receive = url("upload", sent)
    records = url("history", sent)
    client.force_login(viewer_signer)
    assert client.get(records).status_code == 200
    assert client.get(receive).status_code == 403
    assert client.post(reveal).status_code == 200
    assert client.get(file).status_code == 200
    client.force_login(viewer_accessioner)
    offered = payload(sent, client.get(receive), reason="Synthetic replacement.")
    grant = viewer_accessioner.user_permissions.get()
    CapabilityEnd.objects.create(
        user=viewer_accessioner, permission=grant, ends_at=timezone.now() - timedelta(days=1)
    )
    assert client.post(receive, offered).status_code == 403
    assert client.post(reveal).status_code == 403
    assert client.get(file).status_code == 404
    grant_emergency(accessioner)
    make_use(accessioner, sent.case)
    client.force_login(accessioner)
    assert client.get(records).status_code == 200
    assert client.get(receive).status_code == 403
    assert client.post(reveal).status_code == 403
    assert client.get(file).status_code == 404
    client.force_login(make_user("example-portal-referral", client=clinic))
    assert client.get(records).status_code in (302, 403, 404)
    assert client.get(receive).status_code in (302, 403, 404)
    refused = (client.post(reveal), client.get(file))
    assert all(response.status_code in (302, 403, 404) for response in refused)
    confirm = reverse("account-confirm-reveal")
    assert all(confirm not in response.get("Location", "") for response in refused)
    assert AccessRecord.objects.filter(kind=AccessKind.REVEALED).count() == 1
    assert AccessRecord.objects.filter(kind=AccessKind.FILE).count() == 1
    assert Source.objects.count() == 1


def test_cancelled_case_and_reporting_cancellation_have_distinct_history(
    client, sent, inside, supervisor, material
):
    source = sources.upload(**intake(supervisor, sent))
    returns.scan(**scanning(supervisor, sent, inside))
    other = dispatch.send(
        **sending(supervisor, sent.case, sent.laboratory_revision, material.slide)
    )
    dispatch.cancel(**decision(supervisor, other, "cancel"))
    client.force_login(supervisor)
    history = client.get(url("history", other))
    assert b"Report request cancelled" in history.content
    assert b"Case cancelled" not in history.content
    blocked = client.get(url("upload", other))
    assert b"The report request was cancelled." in blocked.content
    assert b"Return to Original reports" in blocked.content
    assert blocked.context["form"] is None
    assert client.post(url("reveal", other, source)).status_code == 404
    assert client.get(url("withdraw", other, source)).status_code == 404
    returns.scan(**scanning(supervisor, other, inside))
    issued.cancel_case(actor=supervisor, case_id=sent.case_id, reason="Synthetic duplicate.")
    history = client.get(url("history", sent))
    assert b"Case cancelled" in history.content and b"Latest receipt" in history.content
    assert url("withdraw", sent, source).encode() not in history.content
    assert client.post(url("reveal", sent, source)).status_code == 200
    immediate()


@pytest.mark.usefixtures("renderer")
def test_receipt_after_signature_without_return(client, slide_case, signer, supervisor, outside):
    case, slide = slide_case
    sent = dispatch.send(**sending(supervisor, case, outside, slide))
    client.force_login(supervisor)
    receive = url("upload", sent)
    old = client.get(receive)
    sign(signer, case)
    stale = client.post(receive, payload(sent, old, upload=upload_file(SECOND)))
    assert CHANGE in stale.content
    private_free(stale)
    form = client.get(receive)
    assert b"Signed case" in form.content
    assert client.post(receive, payload(sent, form)).status_code == 302
    assert Source.objects.get().target_id is not None
    immediate()


def test_history_query_count_stays_bounded_with_more_receipts_and_a_review(
    client, sent, supervisor, other_patient
):
    sources.upload(**intake(supervisor, sent))
    client.force_login(supervisor)
    records = url("history", sent)
    assert client.get(records).status_code == 200
    with CaptureQueriesContext(connection) as initial:
        response = client.get(records)
    assert response.status_code == 200 and b"Original 1" in response.content
    for index in range(4):
        sources.upload(**intake(supervisor, sent, report_number=f"Example {index}"))
    move(supervisor, sent.case_id, other_patient)
    sources.review(**action(supervisor, sent, "review"))
    sources.withdraw(**action(supervisor, sent, index=2))
    with CaptureQueriesContext(connection) as expanded:
        response = client.get(records)
    assert response.status_code == 200
    assert b"Original 5" in response.content and b"Reviewed after patient move" in response.content
    assert b"Withdrawn by" in response.content and len(initial) == len(expanded)
    private_free(response)
    immediate()


def test_receipt_without_active_performing_laboratories_explains_the_block(
    client, sent, supervisor
):
    lab = sent.laboratory_revision
    directory.update_laboratory(
        actor=supervisor,
        laboratory_id=lab.laboratory_id,
        expected_revision=lab.revision,
        name=lab.name,
        address=lab.address,
        location_revision_id=lab.location_revision_id,
        is_active=False,
        reason="Synthetic retirement.",
    )
    client.force_login(supervisor)
    history = client.get(url("history", sent))
    receive = client.get(url("upload", sent))
    assert b"No original reports received" in history.content
    for response in (history, receive):
        assert response.status_code == 200 and b"Ask a supervisor" in response.content
        assert b"performing laboratories available in the register." in response.content
        private_free(response)
    assert receive.context["form"] is None
    assert url("upload", sent).encode() not in history.content
