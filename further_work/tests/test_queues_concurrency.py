"""The next queue snapshot sees only the transition that won the case lock."""

import pytest
from django.urls import reverse

from further_work import services
from histology.status import READY_FOR_REVIEW
from reports.tests.conftest import *  # noqa: F403
from reports.tests.test_concurrency import race

from .test_domain import action
from .test_queues import BENCH, WAITING, dashboard, queue, request_unstained, rows

pytestmark = pytest.mark.django_db(transaction=True)


def test_concurrent_completion_or_cancellation_removes_one_order_from_both_figures(
    client, slide_case, signer, histotechnologist
):
    case, slide = slide_case
    order = request_unstained(case, slide, signer)
    client.force_login(signer)
    assert dashboard(client, WAITING)["count"] == 1
    client.force_login(histotechnologist)
    assert dashboard(client, BENCH)["count"] == 1
    produce = action(histotechnologist, order, "produce")
    cancel = action(signer, order, "cancel")

    completed, cancelled = race(
        [
            lambda: services.produce(**produce),
            lambda: services.cancel(**cancel, reason="Withdraw pending work."),
        ]
    )

    assert sorted((completed[0], cancelled[0])) == ["ok", "refused"]
    assert dashboard(client, BENCH)["count"] == 0
    assert not rows(queue(client, "queue"))
    client.force_login(signer)
    assert dashboard(client, WAITING)["count"] == 0
    assert not rows(queue(client, "waiting"))
    ready = client.get(reverse("signout:worklist"), {"group": "ready"})
    assert [row["status"] for row in ready.context["page_obj"]] == [READY_FOR_REVIEW]
