"""The fit of sign-out with case corrections (#19): one refusal of a closed case, one selector of
open work, the file rule and CC-30, for a signed-out and a cancelled case alike. Synthetic data
only."""

import pytest
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from attachments.services import withdraw_attachment
from cases import status
from cases.selectors import case_records, open_cases, readable_cases
from cases.services import CANCELLED, attach_files, lock_case_parts
from cases.tests.issued import cancel_case
from histology.selectors import grossing_cases, microtomy_blocks, staining_cases
from reports.tests.conftest import *  # noqa: F403 - the sign-out fixtures
from reports.tests.conftest import sign
from signout import diagnosis
from signout import services as assignments
from signout.models import Diagnosis
from signout.selectors import unassigned_cases, worklist_cases
from signout.tests.diagnosis_helpers import post_diagnosis

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]

REASON = "Synthetic request withdrawn by the clinic."


@pytest.fixture(params=["signed_out", "cancelled"])
def closed_case(request, drafted, signer, accessioner):
    """`drafted` closed one way or the other: (case, its stage)."""
    if request.param == "signed_out":
        sign(signer, drafted)
    else:
        cancel_case(actor=accessioner, case_id=drafted.pk, reason=REASON)
    drafted.refresh_from_db()
    return drafted, request.param


LABELS = {"signed_out": "Signed out", "cancelled": "Cancelled"}


# --- One refusal, one place ---------------------------------------------------------------------


def test_the_case_lock_refuses_every_closed_stage_in_one_refusal(closed_case, supervisor):
    case, stage = closed_case
    with pytest.raises(ValidationError) as refused, transaction.atomic():
        lock_case_parts(actor=supervisor, case_id=case.pk)
    assert refused.value.code == "closed" and refused.value.params == {"stage": stage}
    assert refused.value.messages == [
        f"This case is closed: it is {LABELS[stage]}, so it takes no more work. Nothing was saved."
    ]


def test_signout_says_the_closed_case_in_its_own_words_by_its_stage(
    closed_case, signer, supervisor, pathologist
):
    case, stage = closed_case
    expected_draft = CANCELLED if stage == "cancelled" else diagnosis.NOT_OPEN
    expected_assign = CANCELLED if stage == "cancelled" else assignments.NOT_OPEN
    draft = Diagnosis.objects.filter(case=case).first()
    with pytest.raises(ValidationError) as refused:
        diagnosis.remove_diagnosis(
            actor=signer, case_id=case.pk, diagnosis_id=draft.pk, expected_revision=draft.revision
        )
    assert refused.value.messages == [expected_draft]
    with pytest.raises(ValidationError) as refused:
        assignments.assign_case(
            actor=supervisor,
            case_id=case.pk,
            pathologist=pathologist.pk,
            seen=case.assignments.get(replaced_by__isnull=True).pk,
            reason="Synthetic coverage.",
        )
    assert refused.value.messages == [expected_assign]


# --- Open work ----------------------------------------------------------------------------------


def test_open_work_leaves_out_every_closed_stage_and_its_pages_stay_readable(
    closed_case, supervisor, signer
):
    case, stage = closed_case
    assert case.pk not in open_cases(supervisor)
    assert case.pk in case_records(supervisor)
    assert (case.pk in readable_cases(supervisor)) is (stage == "signed_out")
    for selected in (
        grossing_cases(supervisor),
        staining_cases(supervisor),
        worklist_cases(supervisor, signer.pk),
        unassigned_cases(supervisor),
    ):
        assert not selected.filter(pk=case.pk).exists()
    assert not microtomy_blocks(supervisor).filter(part__case=case).exists()


def test_the_case_list_open_choice_uses_the_registered_condition(client, closed_case, supervisor):
    case, stage = closed_case
    client.force_login(supervisor)

    def listed(**params):
        response = client.get(reverse("cases:list"), {"q": case.number, **params})
        return response.context["page_obj"].paginator.count

    assert listed(status=status.OPEN) == 0
    assert listed(status=stage) == 1 and listed() == 1


def test_a_signed_out_cases_own_pages_stay_readable(client, drafted, signer, supervisor):
    version = sign(signer, drafted)
    client.force_login(supervisor)
    for route in ("cases:detail", "signout:case"):
        assert client.get(reverse(route, args=[drafted.pk])).status_code == 200, route
    assert client.get(reverse("reports:version", args=[version.number])).status_code == 200


# --- Files --------------------------------------------------------------------------------------


def test_a_closed_case_takes_no_file(closed_case, accessioner):
    case, stage = closed_case
    with pytest.raises(ValidationError) as refused:
        attach_files(
            actor=accessioner,
            case_id=case.pk,
            files=[inspect_bytes("scan.txt", b"Synthetic requisition")],
        )
    assert refused.value.code == "closed" and refused.value.params == {"stage": stage}
    assert not Attachment.objects.filter(owner_type="cases.case", owner_id=str(case.pk)).exists()


def test_a_closed_case_gives_no_file_up(drafted, signer, accessioner, supervisor):
    (scan,) = attach_files(
        actor=accessioner,
        case_id=drafted.pk,
        files=[inspect_bytes("scan.txt", b"Synthetic requisition")],
    )
    sign(signer, drafted)
    with pytest.raises(ValidationError) as refused:
        withdraw_attachment(actor=supervisor, attachment_id=scan.pk, reason="Synthetic mistake.")
    assert refused.value.code == "closed"
    scan.refresh_from_db()
    assert scan.withdrawn_at is None


def test_the_add_files_page_of_a_signed_out_case_says_so(client, drafted, signer, accessioner):
    sign(signer, drafted)
    client.force_login(accessioner)
    url = reverse("cases:files", args=[drafted.pk])
    page = client.get(url)
    text = page.content.decode()
    assert page.status_code == 200 and "so it takes no more files" in text
    assert 'type="file"' not in text
    detail = client.get(reverse("cases:detail", args=[drafted.pk])).content.decode()
    assert url not in detail
    response = client.post(url, {"files": SimpleUploadedFile("late.txt", b"Synthetic")})
    assert response.status_code == 302
    said = [str(message) for message in get_messages(response.wsgi_request)]
    assert said[-1].endswith("Nothing was saved.")
    assert not Attachment.objects.filter(owner_type="cases.case").exists()


# --- CC-30 --------------------------------------------------------------------------------------


@pytest.fixture
def cancelled_with_draft(drafted, signer, accessioner):
    draft = Diagnosis.objects.filter(case=drafted).order_by("pk").first()
    cancel_case(actor=accessioner, case_id=drafted.pk, reason=REASON)
    return drafted, draft


def posted(part_ids, revision):
    return {
        "revision": revision,
        "parts": part_ids,
        "text": "Zzlate typing.",
        "microscopic": "",
        "comment": "",
    }


def test_a_missing_drafts_change_address_answers_as_missing_on_a_cancelled_case(
    client, cancelled_with_draft, signer
):
    case, draft = cancelled_with_draft
    client.force_login(signer)
    parts = list(draft.links.values_list("part_id", flat=True))
    missing = reverse("signout:diagnosis-edit", args=[case.pk, draft.pk + 1000])
    assert client.post(missing, posted(parts, 1)).status_code == 404
    real = reverse("signout:diagnosis-edit", args=[case.pk, draft.pk])
    kept = post_diagnosis(client, real, posted(parts, draft.revision))
    assert kept.status_code == 200 and "Zzlate typing." in kept.content.decode()
    added = post_diagnosis(
        client, reverse("signout:diagnosis-new", args=[case.pk]), posted(parts, 0)
    )
    assert added.status_code == 200 and "Zzlate typing." in added.content.decode()
