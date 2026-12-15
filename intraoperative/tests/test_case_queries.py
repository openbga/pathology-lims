"""Case summaries reuse current permissions and part facts without growing with history."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import SIGN_OUT_CAPABILITY
from cases.tests.test_correction_services import move
from cases.tests.test_correction_services import other_patient as other_patient
from histology.microtomy import Cut, cut_slides
from histology.services import gross_part
from intraoperative import selectors
from intraoperative.models import Kind
from intraoperative.tests.factories import correlation, receipt, result
from intraoperative.tests.test_material import voided
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.models import Diagnosis
from signout.services import assign_case
from signout.tests.test_diagnosis_queries import queries

pytestmark = pytest.mark.django_db


def check_actions(client, user, case, *, count, can_receive):
    expected = selectors.summary(user, case.pk)
    assert expected == {"eligible": True, "can_receive": can_receive, "count": count}
    client.force_login(user)
    for name in ("cases:detail", "signout:case"):
        page = client.get(reverse(name, args=[case.pk]))
        assert page.status_code == 200
        assert page.context["intraoperative"] == expected
        assert page.context["case"].intraoperative_count == count


def test_case_actions_match_assignment_grants_and_holds(
    client, drafted, accessioner, signer, pathologist, billing, make_user, reason
):
    dual = make_user("dual-reader", "pathologist", "client_services")
    voided(accessioner, receipt(accessioner, drafted))
    for person, allowed in ((dual, True), (pathologist, False), (billing, False)):
        check_actions(client, person, drafted, count=1, can_receive=allowed)
    CapabilityEnd.objects.create(
        user=signer,
        permission=signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY),
        ends_at=timezone.now() - timedelta(days=1),
    )
    # Receipt still belongs to the assigned pathologist after their signing grant ends.
    first, second = drafted.parts.order_by("sequence")
    raised(accessioner, drafted, reason, first)
    check_actions(client, signer, drafted, count=1, can_receive=True)
    held = raised(accessioner, drafted, reason, second)
    check_actions(client, signer, drafted, count=1, can_receive=False)
    decided(accessioner, held)
    raised(accessioner, drafted, reason)
    check_actions(client, dual, drafted, count=1, can_receive=False)


def test_review_queries_stay_flat_and_signed_history_remains_read_only(
    client, slide_case, signer, synthetic_pdf
):
    case, slide = slide_case
    client.force_login(signer)
    arrived = receipt(signer, case, kind=Kind.FROZEN)
    reported = result(signer, arrived, block_ids=[slide.block_id], slide_ids=[slide.pk])
    correlation(signer, reported)
    url = reverse("signout:case", args=[case.pk])
    small, first = queries(client, url)
    assert first.context["frozen_blocks"] == {slide.block_id}
    for _ in range(5):
        voided(signer, receipt(signer, case))
    large, later = queries(client, url)
    assert small == large
    assert later.context["frozen_blocks"] == {slide.block_id}
    assert later.context["intraoperative"]["count"] == 6
    sign(signer, case)
    check_actions(client, signer, case, count=6, can_receive=False)


def test_diagnosis_editors_mark_only_current_frozen_blocks(
    client, case, signer, supervisor, assistant, histotechnologist, patient, other_patient
):
    first, second = case.parts.order_by("sequence")
    _, (unlinked, linked) = gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=first.pk,
        description="Synthetic specimen description.",
        submission="entire",
        tissue_kept=False,
        blocks=["Unlinked synthetic tissue.", "Linked synthetic tissue."],
    )
    (slide,) = cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(linked.pk, 1, 1)], kind="unstained"
    )
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    arrived = receipt(signer, case, part=first, kind=Kind.FROZEN)
    client.force_login(signer)
    review = reverse("signout:case", args=[case.pk])
    add = reverse("signout:diagnosis-new", args=[case.pk])
    marker = b"Frozen</span>"

    def shown(url, *, frozen=False):
        response = client.get(url)
        assert response.status_code == 200 and "no-store" in response["Cache-Control"]
        cells = re.findall(rb"<dt>Blocks</dt><dd>(.*?)</dd>", response.content, re.DOTALL)
        blocks = b"".join(cells)
        assert unlinked.content_note.encode() in blocks
        assert linked.content_note.encode() in blocks
        assert blocks.count(marker) == int(frozen)
        if frozen:
            placement = marker + rb"\s*: " + re.escape(linked.content_note.encode())
            assert re.search(placement, blocks)
        return response

    shown(add)
    result(signer, arrived, block_ids=[linked.pk], slide_ids=[slide.pk])
    shown(review, frozen=True)
    form = shown(add, frozen=True).context["form"]
    saved = client.post(
        add,
        {
            **{name: form[name].value() for name in ("revision", "patient_context", "review")},
            "parts": [first.pk, second.pk],
            "text": "Synthetic grouped diagnosis.",
        },
    )
    assert saved.status_code == 302 and saved.url == review
    draft = Diagnosis.objects.get(case=case)
    change = reverse("signout:diagnosis-edit", args=[case.pk, draft.pk])
    assert set(shown(change, frozen=True).context["form"]["parts"].value()) == {first.pk, second.pk}
    voided(signer, arrived)
    shown(change)

    new_receipt = receipt(signer, case, part=first, kind=Kind.FROZEN)
    result(signer, new_receipt, block_ids=[linked.pk], slide_ids=[slide.pk])
    shown(change, frozen=True)
    move(supervisor, case, patient, other_patient)
    shown(change)
    move(supervisor, case, other_patient, patient)
    shown(change)
