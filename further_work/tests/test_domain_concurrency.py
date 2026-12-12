"""Use independent connections and the same synthetic report signer as release tests."""

import pytest

from cases.status import status_of
from further_work import services
from further_work.models import EventKind, Order
from further_work.status import FURTHER_WORK, awaiting, outstanding
from reports.models import ReportVersion
from reports.stage import SIGNED_OUT
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import seen_by, sign
from reports.tests.test_concurrency import race, signing

from .test_domain import action, placement

pytestmark = pytest.mark.django_db(transaction=True)


def test_unsigned_request_and_first_signature_have_one_winner(slide_case, signer, synthetic_pdf):
    case, slide = slide_case
    request = placement(case, slide, signer)
    ordered, signed = race(
        [lambda: services.place(**request), signing(signer, case, seen_by(signer, case))]
    )
    assert sorted([ordered[0], signed[0]]) == ["ok", "refused"]
    if ordered[0] == "ok":
        assert status_of(signer, case) == FURTHER_WORK
        assert outstanding().get() == ordered[1]
        assert not ReportVersion.objects.exists()
    else:
        assert status_of(signer, case) == SIGNED_OUT
        assert ReportVersion.objects.count() == 1
        assert not Order.objects.exists()


def test_completion_or_cancellation_wins_once(slide_case, signer, synthetic_pdf, histotechnologist):
    case, slide = slide_case
    sign(signer, case)
    order = services.place(
        **placement(case, slide, signer, target_id=ReportVersion.objects.get().pk)
    )
    services.produce(**action(histotechnologist, order, "produce"))
    services.stain(**action(histotechnologist, order, "stain"))
    check = action(histotechnologist, order, "check")
    cancel = action(signer, order, "cancel")
    finished, withdrawn = race(
        [
            lambda: services.check(**check),
            lambda: services.cancel(**cancel, reason="Withdraw this request."),
        ]
    )
    assert sorted([finished[0], withdrawn[0]]) == ["ok", "refused"]
    assert order.events.filter(kind__in=[EventKind.CANCELLED, EventKind.COMPLETED]).count() == 1
    assert not outstanding().exists()
    assert awaiting().exists() == (finished[0] == "ok")


def test_concurrent_retry_records_one_request(slide_case, signer):
    case, slide = slide_case
    request = placement(case, slide, signer)
    first, second = race([lambda: services.place(**request), lambda: services.place(**request)])
    assert first[0] == second[0] == "ok"
    assert first[1] == second[1] == Order.objects.get()
