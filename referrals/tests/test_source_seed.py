"""The sealed demo receives only a protected placeholder, using ordinary receipt authority."""

import hashlib
import os

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse

from accounts.confirmation import PASSWORD_FIELD
from accounts.models import User
from attachments.models import Attachment
from cases.status import status_of
from catalog.selectors import default_stain
from core import reveal_confirmation
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide, SlideKind
from histology.seed import finish_demo_slides
from histology.status import READY_FOR_REVIEW
from referrals import dispatch_selectors, returns, seed, source_selectors, sources
from referrals.models import ReturnAttempt, Source
from reports.models import ReportVersion

from .test_dispatch_seed import demo_passwords as demo_passwords
from .test_dispatch_seed import dispatch_example as dispatch_example
from .test_dispatch_seed import partial_return

pytestmark = pytest.mark.django_db
OWNER = "referrals.source"


def original_file(source):
    return Attachment.objects.get(owner_type=OWNER, owner_id=str(source.pk))


def upload_file():
    return SimpleUploadedFile("demonstration.pdf", seed._placeholder_pdf(), "application/pdf")


@pytest.mark.confirmation
def test_demo_original_is_attributed_and_accessible_only_through_approved_reads(
    dispatch_example, client, caplog
):
    sent = dispatch_example
    actor = User.objects.get(username="demo_client_services")
    source = Source.objects.get()
    file = original_file(source)
    pdf = bytes(file.blob.data)
    assert source.dispatch == sent and source.dispatch_revision == sent.revisions.get()
    assert source.sequence == 1 and not source.target_id and not source.patient_confirmed
    assert source.actor == file.uploaded_by == actor
    assert source.locations.get().laboratory_revision_id == sent.laboratory_revision_id
    assert not file.is_withdrawn and file.original_name == "original.pdf"
    assert file.content_type == "application/pdf" and file.size == len(pdf)
    assert file.sha256 == hashlib.sha256(pdf).hexdigest()
    assert pdf == seed._placeholder_pdf() and b"(Demonstration document) Tj" in pdf
    assert sent.case.number.encode() not in pdf and seed.DEMO_REPORT_NUMBER.encode() not in pdf
    assert dispatch_selectors.outstanding().filter(dispatch=sent).count() == 1
    assert not ReportVersion.objects.exists()
    source_audit = AuditEvent.objects.get(action="referrals.source")
    file_audit = AuditEvent.objects.get(action="attachment.added", object_id=str(file.pk))
    assert source_audit.actor == file_audit.actor == actor
    assert source_audit.after == {
        "case": sent.case_id,
        "dispatch": sent.pk,
        "source": source.pk,
        "sequence": 1,
    }
    assert file_audit.after == {"owner_type": OWNER, "owner_id": str(source.pk)}

    case_url = reverse("cases:detail", args=[sent.case_id])
    key = [sent.case_id, sent.pk]
    dispatch_url = reverse("referrals:dispatch-detail", args=key)
    history = reverse("referrals:source-history", args=key)
    receive = reverse("referrals:source-upload", args=key)
    reveal = reverse("referrals:source-reveal", args=[*key, source.pk])
    download = reverse("attachments:download", args=[file.pk])
    private = (seed.DEMO_REPORT_NUMBER, file.sha256, "original.pdf", "Demonstration document")

    client.force_login(actor)
    assert dispatch_url.encode() in client.get(case_url).content
    assert history.encode() in client.get(dispatch_url).content
    page = client.get(history)
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert b"Original 1" in page.content
    assert sent.laboratory_revision.name.encode() in page.content
    assert all(url.encode() in page.content for url in (receive, reveal, download))
    assert not any(value.encode() in page.content for value in private)

    reveal_confirmation.save_rule(
        actor=User.objects.get(username="demo_admin"),
        first_reveal=True,
        expected_revision=0,
        reason="Demonstration confirmation setting.",
    )
    number_waiting = client.post(reveal)
    file_waiting = client.get(download, HTTP_REFERER=history)
    assert number_waiting.status_code == file_waiting.status_code == 302
    assert number_waiting.url == file_waiting.url
    reads = AccessRecord.objects.filter(kind__in=(AccessKind.REVEALED, AccessKind.FILE))
    assert not reads.exists()
    assert (
        client.post(
            reverse("account-confirm-reveal"),
            {PASSWORD_FIELD: os.environ["DEMO_PASSWORD"], "next": history},
        ).url
        == history
    )
    number = client.post(reveal)
    assert number.status_code == 200 and seed.DEMO_REPORT_NUMBER.encode() in number.content
    assert "no-store" in number["Cache-Control"]
    response = client.get(download)
    assert response.status_code == 200 and response.content == pdf
    assert "no-store" in response["Cache-Control"]
    assert "attachment-" in response["Content-Disposition"]

    client.force_login(User.objects.get(username="demo_billing"))
    page = client.get(history)
    assert page.status_code == 200 and b"Original 1" in page.content
    assert not any(
        value.encode() in page.content for value in (*private, receive, reveal, download)
    )
    assert client.post(reveal).status_code == 403
    assert client.get(download).status_code == 404

    client.force_login(User.objects.get(username="demo_client_site"))
    for denied in (client.get(history), client.post(reveal), client.get(download)):
        assert denied.status_code in (302, 403, 404)
        assert not any(value.encode() in denied.content for value in private)

    assert set(reads.values_list("kind", "object_type", "object_id")) == {
        (AccessKind.REVEALED, OWNER, str(source.pk)),
        (AccessKind.FILE, "attachments.attachment", str(file.pk)),
    }
    assert reads.count() == 2
    assert all(
        read.account_id == actor.pk
        and read.capacity == AccessCapacity.LABORATORY
        and read.patient_at_read_id == source.patient_id
        for read in reads
    )
    assert not any(value in caplog.text for value in private)


def test_exact_receipt_retry_and_seed_reentry_keep_one_copy(demo_passwords, monkeypatch):
    upload = sources.upload
    recorded = []

    def exercise_retry(**fields):
        source = upload(**fields)
        assert upload(**(fields | {"upload": upload_file()})) == source
        with pytest.raises(ValidationError):
            upload(**(fields | {"upload": upload_file(), "report_number": "DEMO-DIFFERENT-NUMBER"}))
        recorded.append(source.pk)
        return source

    monkeypatch.setattr(sources, "upload", exercise_retry)
    call_command("seed_demo", verbosity=0)
    source = Source.objects.get()
    file = original_file(source)
    call_command("seed_demo", verbosity=0)
    assert recorded == [Source.objects.get().pk] == [source.pk]
    assert original_file(source) == file
    assert AuditEvent.objects.filter(action="referrals.source").count() == 1


@pytest.mark.parametrize("refusal", ["inactive", "role", "grant", "receipt"])
def test_receipt_refusal_leaves_the_manual_dispatch_example(demo_passwords, monkeypatch, refusal):
    if refusal == "receipt":
        upload = sources.upload

        def refuse(**fields):
            upload(**fields)
            raise ValidationError("Synthetic receipt refusal.")

        monkeypatch.setattr(sources, "upload", refuse)
    else:
        scan = returns.scan

        def restrict_intake(**fields):
            attempt = scan(**fields)
            actor = User.objects.get(username="demo_client_services")
            if refusal == "inactive":
                actor.is_active = False
                actor.save(update_fields=["is_active"])
            elif refusal == "role":
                actor.groups.clear()
            else:
                actor.user_permissions.clear()
            return attempt

        monkeypatch.setattr(returns, "scan", restrict_intake)

    call_command("seed_demo", verbosity=0)
    sent = partial_return()
    assert ReturnAttempt.objects.get().line.dispatch == sent
    assert dispatch_selectors.outstanding().filter(dispatch=sent).count() == 1
    assert not Source.objects.exists() and not Attachment.objects.filter(owner_type=OWNER).exists()
    assert not AuditEvent.objects.filter(action="referrals.source").exists()


def test_returning_the_block_leaves_a_path_to_first_sign_out(dispatch_example):
    sent = dispatch_example
    bench = User.objects.get(username="demo_histotechnologist")
    pathologist = User.objects.get(username="demo_pathologist")
    cuts = [
        Cut(block_id, 1, 1)
        for block_id in Block.objects.filter(
            part__case_id=sent.case_id, slides__isnull=True
        ).values_list("pk", flat=True)
    ]
    assert len(cuts) == 2
    cut_slides(
        actor=bench,
        case_id=sent.case_id,
        cuts=cuts,
        kind=SlideKind.INITIAL,
        stain=default_stain().pk,
    )
    detail = dispatch_selectors.detail(bench, sent.case_id, sent.pk)
    (block,) = (line for line in detail.lines if line.out)
    cabinet = next(place for place in detail.locations if place.code == "DEMO-CABINET")
    returns.scan(
        actor=bench,
        case_id=sent.case_id,
        dispatch_id=sent.pk,
        line_id=block.pk,
        token=block.return_token,
        identifier=block.identifier,
        location_revision_id=cabinet.pk,
    )
    slides = Slide.objects.filter(part__case_id=sent.case_id).select_related("stain_revision")
    finish_demo_slides(bench, sent.case_id, slides)
    assert status_of(pathologist, sent.case_id) == READY_FOR_REVIEW
    assert not dispatch_selectors.outstanding().filter(dispatch=sent).exists()
    assert Source.objects.get(dispatch=sent).target_id is None


@pytest.mark.django_db(transaction=True)
def test_reset_restores_only_the_original_placeholder(dispatch_example, monkeypatch):
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    actor = User.objects.get(username="demo_client_services")
    sent = dispatch_example
    page = source_selectors.history(actor, sent.case_id, sent.pk)
    sources.upload(
        actor=actor,
        case_id=sent.case_id,
        dispatch_id=sent.pk,
        token=page.token,
        report_number="DEMO-REPLACEMENT",
        laboratory_revision_ids=[sent.laboratory_revision_id],
        upload=upload_file(),
        reason="Demonstration replacement.",
    )
    assert Source.objects.count() == 2

    for _ in range(2):
        call_command("reset_demo", interactive=False, verbosity=0)
        source = Source.objects.with_number().get()
        assert source.sequence == 1 and source.report_number == seed.DEMO_REPORT_NUMBER
        assert bytes(original_file(source).blob.data) == seed._placeholder_pdf()
        assert not ReportVersion.objects.exists()
