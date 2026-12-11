"""Independent release checks for signed histology (review round 2, the reviewer's module adopted:
SO04's rest). Its requisition-file test is not adopted: by the owner's decision a closed case takes
no file (cases.apps), so a late requisition is refused, as test_review_round2_fit.py checks. Its
sign-first race is in test_review_round2_race.py."""

import pytest
from django.core.exceptions import ValidationError
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from attachments.services import withdraw_attachment
from cases.status import status_of
from core.models import AuditEvent
from histology.checking import histology_work, reject_slide
from histology.models import Slide
from histology.services import add_photographs
from histology.tests.test_services import photo
from reports.tests import test_concurrency as concurrency
from reports.tests.conftest import *  # noqa: F403 - use the branch's ordinary release fixtures
from reports.tests.conftest import sign
from reports.tests.test_review_round1_workflow import bench_work, listed

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]
held_render = concurrency.held_render


def test_gross_photograph_withdrawal_cannot_change_released_histology(
    slide_case, signer, assistant, supervisor
):
    case, slide = slide_case
    (picture,) = add_photographs(
        actor=assistant, case_id=case.pk, part_id=slide.part_id, files=[photo("example.png")]
    )
    sign(signer, case)
    work_before = histology_work(case.pk)
    history = AuditEvent.objects.filter(
        action="attachment.withdrawn",
        object_type="attachments.attachment",
        object_id=str(picture.pk),
    )
    try:
        withdraw_attachment(
            actor=supervisor, attachment_id=picture.pk, reason="Example correction."
        )
    except ValidationError:
        pass
    picture.refresh_from_db()
    assert (picture.withdrawn_at, histology_work(case.pk) - work_before, history.count()) == (
        None,
        0,
        0,
    )


@pytest.mark.parametrize("legacy_pending", [False, True], ids=["historical", "previously-pending"])
def test_a_released_rejection_is_visible_in_history_and_absent_from_active_bench_work(
    client, slide_case, signer, histotechnologist, legacy_pending
):
    case, slide = slide_case
    reason = "Synthetic folded section."
    if legacy_pending:
        # Before the closure fix a checked slide could be rejected after sign-out. Represent
        # the persisted slide as it stood when that installation was upgraded.
        sign(signer, case)
        Slide.objects.filter(pk=slide.pk).update(
            rejected_at=timezone.now(),
            rejected_by=histotechnologist,
            rejected_reason=reason,
            to_cut_again=True,
            revision=F("revision") + 1,
        )
    else:
        reject_slide(
            actor=histotechnologist,
            case_id=case.pk,
            slide_id=slide.pk,
            expected_revision=slide.revision,
            reason=reason,
            to_cut_again=False,
        )
        sign(signer, case)

    client.force_login(histotechnologist)
    assert status_of(histotechnologist, case) == "signed_out"
    assert listed(client, "histology:rejected", q=case.number) == 1
    staining = client.get(reverse("histology:staining-case", args=[case.pk]))
    assert staining.status_code == 200 and reason.encode() in staining.content
    action_url = reverse("histology:cut-again", args=[case.pk, slide.pk])
    assert action_url.encode() not in staining.content
    assert client.get(action_url).url == reverse("cases:detail", args=[case.pk])
    work = bench_work(client, histotechnologist, case)
    assert work == dict.fromkeys(work, 0)
