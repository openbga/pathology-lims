"""Case summaries reuse current permissions and part facts without growing with history."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import SIGN_OUT_CAPABILITY
from intraoperative import selectors
from intraoperative.models import Kind
from intraoperative.tests.factories import correlation, receipt, result
from intraoperative.tests.test_material import voided
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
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
