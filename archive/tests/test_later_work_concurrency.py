"""Two people save conflicting changes to one item at the same time: the first is saved, and the
second waits for it and is then refused."""

from functools import partial

import pytest

from archive import disposals, loans
from archive.models import Disposal, LoanItem
from further_work import services as orders
from further_work.models import Order
from referrals import dispatch
from referrals.models import Dispatch
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import sending
from requisitions.tests.test_concurrency import in_order

from .later_work import authorize, new_loan, today
from .test_later_work import act, order
from .test_later_work import received as received

pytestmark = pytest.mark.django_db(transaction=True)


def sending_out(bench, signed, identifier=None):
    loan = new_loan(bench, signed.case)
    return partial(
        loans.send_item,
        actor=bench,
        loan_id=loan.pk,
        identifier=identifier or signed.block_id,
    )


@pytest.mark.parametrize("slide", [False, True])
@pytest.mark.parametrize("lend_first", [True, False])
def test_an_order_and_a_loan_of_its_block(signed, signer, histotechnologist, slide, lend_first):
    lend = sending_out(histotechnologist, signed)
    place = partial(orders.place, **order(signer, signed, slide=slide))
    in_order(*((lend, place) if lend_first else (place, lend)))
    assert LoanItem.objects.exists() is lend_first
    assert Order.objects.exists() is not lend_first


@pytest.mark.parametrize("lend_first", [True, False])
def test_a_send_out_and_a_loan_of_one_block(signed, histotechnologist, outside, lend_first):
    lend = sending_out(histotechnologist, signed)
    send = partial(dispatch.send, **sending(histotechnologist, signed.case, outside, signed.block))
    in_order(*((lend, send) if lend_first else (send, lend)))
    assert LoanItem.objects.exists() is lend_first
    assert Dispatch.objects.exists() is not lend_first


@pytest.mark.parametrize("reopen_first", [True, False])
def test_a_reopening_and_a_loan_of_its_block(signed, signer, histotechnologist, reopen_first):
    from .test_later_work import action

    request = orders.place(**order(signer, signed))
    act(histotechnologist, request, "produce")
    reopen = partial(orders.invalidate, **action(signer, request, "invalidate"), reason="Again.")
    lend = sending_out(histotechnologist, signed)
    in_order(*((reopen, lend) if reopen_first else (lend, reopen)))
    assert LoanItem.objects.exists() is not reopen_first


@pytest.mark.parametrize("dispose_first", [True, False])
def test_an_order_and_the_disposal_of_its_block(
    signed, signer, due_rules, authorizer, histotechnologist, dispose_first
):
    disposal = authorize(authorizer, signed.case)
    dispose = partial(
        disposals.record_disposal,
        actor=histotechnologist,
        disposal_id=disposal.pk,
        expected_revision=disposal.revision,
        disposed_on=today(),
    )
    place = partial(orders.place, **order(signer, signed))
    in_order(*((dispose, place) if dispose_first else (place, dispose)))
    assert Disposal.objects.get().recorded_at is not None or not dispose_first
    assert Order.objects.exists() is not dispose_first
