"""Sign-out guidance when a consultation blocks signing or expires the review."""

import pytest
from django.urls import reverse

from cases.tests.conftest import PASSWORD
from intraoperative import reporting, selectors, services
from intraoperative.tests.factories import receipt
from reports.rules import NOT_ALLOWED
from reports.tests.conftest import nothing_signed

pytestmark = pytest.mark.django_db


def test_sign_out_guidance_for_pending_and_then_voided_receipt(
    client, signer, slide_case, assistant
):
    case, _ = slide_case
    client.force_login(signer)
    url = reverse("reports:sign", args=[case.pk])
    ready = client.get(url)
    assert ready.status_code == 200
    assert not ready.context["reviewed_material"]
    assert b"with your password at the end of the page" in ready.content
    assert b'name="confirm_password"' in ready.content

    arrived = receipt(signer, case)
    pending = client.get(url)
    assert pending.status_code == 200
    assert pending.context["preview"].blockers == (reporting.PENDING,)
    assert b"Resolve the items under Cannot sign yet before signing." in pending.content
    assert b"with your password at the end of the page" not in pending.content
    assert b'name="confirm_password"' not in pending.content

    services.void(
        actor=signer,
        case_id=case.pk,
        entry_id=arrived.entry_id,
        reason="The synthetic consultation was entered in error.",
        seen=selectors.review(signer, case.pk, "void", arrived.entry_id).seen,
    )
    stale = client.post(url, {"seen": ready.context["preview"].seen, "confirm_password": PASSWORD})
    assert stale.status_code == 200
    assert stale.context["changed"]
    assert stale.context["preview"].content == ready.context["preview"].content
    assert not stale.context["preview"].blockers
    assert stale.context["reviewed_material"]
    assert b"A record the report names changed, even if it was changed back" in stale.content
    assert b"Review the history in Intraoperative consultations." in stale.content
    assert b"Read it again before you sign." in stale.content
    assert b"with your password at the end of the page" in stale.content
    assert b'name="confirm_password"' in stale.content
    assert nothing_signed()

    client.force_login(assistant)
    staff_review = client.get(url)
    assert staff_review.status_code == 200
    assert staff_review.context["reviewed_material"]
    assert NOT_ALLOWED in staff_review.context["preview"].blockers
    assert reporting.PENDING not in staff_review.context["preview"].blockers
    assert b"Resolve the items under Cannot sign yet before signing." in staff_review.content
    assert b"with your password at the end of the page" not in staff_review.content
    assert b'name="confirm_password"' not in staff_review.content
