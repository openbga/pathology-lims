"""Reportable rejections, private authorization filenames and staff status after resolution."""

import json

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from attachments.inspection import inspect_bytes
from core.models import AuditEvent
from histology.models import Block
from histology.services import correct_grossing, gross_part
from histology.tests.test_staining_services import cut, reject
from reports.models import ReportVersion
from reports.tests.conftest import sign
from requisitions import services
from requisitions.models import Decision, RejectedPart
from signout.diagnosis import save_diagnosis
from signout.services import assign_case

from .helpers import authorizing, contact, decided, gross, oral, raised

pytestmark = pytest.mark.django_db


def test_direct_authorization_upload_keeps_only_the_inspected_extension(case, accessioner):
    request = oral(accessioner, case)
    upload = inspect_bytes("Synthetic-private-name.TXT", b"Written authorization.")
    args = authorizing(accessioner, request)
    args["files"] = [upload]
    (file,) = services.attach_authorization(**args)
    file.refresh_from_db()
    assert file.original_name == "authorization.txt"
    assert file.extension == "txt" and file.sha256 == upload.sha256
    assert "Synthetic-private-name" not in str(
        AuditEvent.objects.get(action="attachment.added").after
    )


@pytest.mark.parametrize("outcome", ["accept", "relabel"])
def test_preview_link_after_final_resolution_reaches_status_only(
    outcome, client, assigned, parts, accessioner, signer, participant, reason
):
    issue = raised(accessioner, assigned, reason, parts[0], specimen_failure=True)
    confirmation = contact(accessioner, issue, participant, result="confirmed")
    decision = decided(
        accessioner,
        issue,
        outcome,
        confirmation_id=confirmation.pk if outcome == "relabel" else None,
    )
    client.force_login(signer)
    preview = client.get(reverse("signout:preview", args=[assigned.pk]))
    destination = reverse("cases:detail", args=[assigned.pk], fragment="requisition-deficiencies")
    assert f'href="{destination}"'.encode() in preview.content
    detail = client.get(destination)
    assert detail.content.count(b'id="requisition-deficiencies"') == 1
    assert b"No current requisition holds." in detail.content
    for private in (
        participant.name,
        issue.note,
        reason.name,
        decision.note,
        decision.condition,
        decision.disposition,
    ):
        assert private.encode() not in detail.content
    for action in ("raise", "contact", "decide"):
        args = [assigned.pk] if action == "raise" else [assigned.pk, issue.pk]
        assert reverse(f"requisitions:{action}", args=args).encode() not in detail.content


def test_first_slide_status_does_not_rule_out_cutting_again(
    client, case, parts, accessioner, reason, assistant, he, histotechnologist
):
    first, second = parts
    decided(accessioner, raised(accessioner, case, reason, first), "reject")
    gross(assistant, second, blocks=["Synthetic block"])
    (slide,) = cut(histotechnologist, case, Block.objects.get(part=second))
    reject(histotechnologist, case, slide)
    client.force_login(histotechnologist)
    page = client.get(reverse("histology:slides", args=[case.pk]))
    assert b"No blocks awaiting first slides" in page.content
    assert b"No blocks to cut" not in page.content
    recut = reverse("histology:cut-again", args=[case.pk, slide.pk])
    assert f'href="{recut}"'.encode() in page.content


def unprintable_grossing(assistant, first):
    grossing, _ = gross_part(
        actor=assistant,
        case_id=first.case_id,
        part_id=first.pk,
        description="Synthetic gross observation \u2603",
        submission="none",
        tissue_kept=False,
    )
    return grossing


def test_correct_gross_description_before_rejection_then_sign_remaining_part(
    case, parts, assistant, accessioner, reason, signer, supervisor, renderer, lab
):
    first, second = parts
    grossing = unprintable_grossing(assistant, first)
    gross(assistant, second)
    issue = raised(accessioner, case, reason, first)
    with pytest.raises(ValidationError, match="gross description") as refusal:
        decided(accessioner, issue, "reject", reviewed_material=True)
    assert grossing.description not in str(refusal.value)
    assert not Decision.objects.exists() and not RejectedPart.objects.exists()
    assert not AuditEvent.objects.filter(action="deficiency.decided").exists()
    corrected = "E\u0301tiquette reviewed."
    correct_grossing(
        actor=assistant,
        case_id=case.pk,
        part_id=first.pk,
        expected_revision=grossing.revision,
        reason="Corrected the unsupported character.",
        description=corrected,
        submission="none",
        tissue_kept=False,
        inking="",
        decalcification="",
    )
    decided(accessioner, issue, "reject", reviewed_material=True)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    save_diagnosis(actor=signer, case_id=case.pk, parts=[second.pk], text="Synthetic finding.")
    sign(signer, case)
    frozen = json.loads(ReportVersion.objects.with_content().get().content)
    assert frozen["parts"][0]["rejected"] and frozen["parts"][0]["gross"] == corrected
    assert frozen["diagnoses"][0]["parts"] == ["B"]


def test_gross_printability_does_not_block_terminal_cancellation(
    case, parts, assistant, accessioner, reason
):
    unprintable_grossing(assistant, parts[0])
    issue = raised(accessioner, case, reason)
    decided(accessioner, issue, "reject", reviewed_material=True, cancel=True)
    case.refresh_from_db()
    assert case.cancelled_at and RejectedPart.objects.count() == len(parts)
