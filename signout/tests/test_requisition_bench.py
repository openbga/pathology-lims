"""Review counts only surviving parts and keeps sign-out subject to requisition holds."""

import pytest
from django.urls import reverse

from catalog.services import create_reason
from core.models import AccessKind, AccessRecord
from histology import checking
from reports.tests.conftest import *  # noqa: F403 - sign-out cases and permissions
from requisitions.tests.helpers import decided, raised
from signout.models import Diagnosis
from signout.tests.diagnosis_helpers import post_diagnosis

pytestmark = pytest.mark.django_db


def test_rejected_part_is_excluded_from_drafting_preview_and_coverage(
    client, assigned, parts, supervisor, signer, accessioner, histotechnologist
):
    first, second = parts
    reason = create_reason(actor=supervisor, code="SIGN-HOLD", name="Synthetic label issue")
    case = assigned
    review = reverse("signout:case", args=[case.pk])
    editor = reverse("signout:diagnosis-new", args=[case.pk])
    preview = reverse("signout:preview", args=[case.pk])
    client.force_login(signer)
    assert [pk for pk, _ in client.get(editor).context["form"].fields["parts"].choices] == [
        first.pk,
        second.pk,
    ]
    sent = checking.send_back(
        actor=signer, case_id=case.pk, reason="Recheck slide records.", seen_handoffs=0
    )
    issue = raised(accessioner, case, reason, first)
    decided(
        accessioner,
        issue,
        "reject",
        reviewed_material=True,
        condition="Label lifted from container.",
        disposition="Specimen rejected at intake.",
    )
    reply = post_diagnosis(
        client,
        editor,
        {"revision": "0", "parts": [first.pk, second.pk], "text": "Synthetic wording."},
    )
    assert b"Part A was rejected and cannot be included in a diagnosis." in reply.content
    assert reply.context["form"]["parts"].value() == [str(second.pk)]
    assert reply.context["form"]["text"].value() == "Synthetic wording."
    assert not Diagnosis.objects.exists()
    assert (
        post_diagnosis(
            client, editor, {"revision": "0", "parts": [second.pk], "text": "Synthetic wording."}
        ).status_code
        == 302
    )

    case_page = client.get(review)
    assert not case_page.context["can_sign"]
    assert case_page.context["uncovered"] == []
    assert b"Part rejected" in case_page.content
    assert b"#requisition-deficiencies" in case_page.content
    assert (
        b"Recheck slide records."
        in client.get(reverse("histology:staining-case", args=[case.pk])).content
    )
    assert AccessRecord.objects.filter(kind=AccessKind.RECORD, account=signer).exists()

    shown = client.get(preview)
    assert not shown.context["missing"]
    assert shown.context["dispositions"][0]["grossing"].part_pk == first.pk
    assert b"Label lifted from container." in shown.content
    assert b"Specimen rejected at intake." in shown.content
    assert b"Internal intake note" not in shown.content
    assert b"Internal decision note" not in shown.content
    assert [
        row["part"].pk for section in shown.context["sections"] for row in section["parts"]
    ] == [second.pk]
    client.force_login(histotechnologist)
    assert client.get(preview).status_code == 403

    client.force_login(signer)
    checking.mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=sent.pk)
    another_hold = raised(accessioner, case, reason, second)
    case_page = client.get(review)
    assert case_page.context["ready"]
    assert not case_page.context["can_sign"]
    assert b"Requisition hold" in case_page.content
    assert b"Requisition hold" in client.get(reverse("signout:worklist")).content
    sign_page = client.get(reverse("reports:sign", args=[case.pk]))
    assert sign_page.context["holding"]
    assert b"#requisition-deficiencies" in sign_page.content
    decided(accessioner, another_hold)
    assert client.get(review).context["can_sign"]
