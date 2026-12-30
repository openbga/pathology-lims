"""A received block on loan is not returned to the referring laboratory until its loan return."""

from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from archive import loans
from archive.guards import ON_LOAN
from archive.models import LoanItem
from archive.tests.later_work import BORROWER, before_the_rules, bring_back, lend, new_loan
from consultations import return_selectors, returns
from histology.models import block_label
from histology.tests.conftest import he as he
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from requisitions.tests.test_concurrency import in_order

from .arrivals import consultation_args as consultation_args
from .return_helpers import commit_checks, submit
from .return_helpers import outside as outside
from .test_material import arrive as arrive
from .test_returned_material import issued as issued
from .test_returned_material import void

pytestmark = pytest.mark.django_db


@pytest.fixture
def received_block(issued):
    case, slide, _version = issued
    block = slide.block
    return case, block, block_label(case.number, block.part.designator, block.number)


def shown(user, case):
    return {item.kind: item.unavailable for item in return_selectors.options(user, case.pk).items}


def test_a_lent_block_is_returned_only_after_its_loan_return(
    received_block, supervisor, histotechnologist, outside, client
):
    case, block, identifier = received_block
    open_form = submit(supervisor, case, outside, block.receipt_line)
    loan = lend(histotechnologist, case, identifier)
    # Its slide is a separate item, and goes back on its own.
    assert shown(supervisor, case) == {"block": ON_LOAN, "slide": ""}
    with pytest.raises(ValidationError):
        returns.record(**open_form)
    with pytest.raises(ValidationError, match="Choose only items available"):
        submit(supervisor, case, outside, block.receipt_line)
    client.force_login(supervisor)
    page = client.get(reverse("consultation_returns:inventory", args=[case.pk]))
    assert ON_LOAN in page.content.decode() and BORROWER not in page.content.decode()
    bring_back(histotechnologist, loan, identifier)
    assert shown(supervisor, case) == {"block": "", "slide": ""}
    returns.record(**submit(supervisor, case, outside, block.receipt_line))
    commit_checks()


def test_the_database_refuses_the_return_of_a_lent_block(
    received_block, supervisor, histotechnologist, outside, monkeypatch
):
    case, block, identifier = received_block
    loan = lend(histotechnologist, case, identifier)
    monkeypatch.setattr(return_selectors, "gone", lambda *args: {})
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        returns.record(**submit(supervisor, case, outside, block.receipt_line))
    assert error.value.__cause__.diag.constraint_name == "archive_work_return"

    # One recorded before this rule can still be corrected and voided, and its loan returned.
    batch = before_the_rules(
        lambda: returns.record(**submit(supervisor, case, outside, block.receipt_line))
    )
    monkeypatch.undo()
    entry = return_selectors.options(supervisor, case.pk).batches[0]
    returns.correct(
        actor=supervisor,
        case_id=case.pk,
        batch_id=batch.pk,
        token=entry.correct_token,
        returned_on=entry.current.returned_on,
        carrier="Another courier",
        reason="Synthetic correction.",
    )
    commit_checks()
    void(supervisor, case, batch)
    commit_checks()
    assert shown(supervisor, case)["block"] == ON_LOAN
    bring_back(histotechnologist, loan, identifier)


def test_the_database_refuses_a_loan_of_a_returned_block(
    received_block, supervisor, histotechnologist, outside
):
    case, block, identifier = received_block
    loan = new_loan(histotechnologist, case)
    returns.record(**submit(supervisor, case, outside, block.receipt_line))
    commit_checks()
    with pytest.raises(ValidationError):
        lend(histotechnologist, case, identifier, loan=loan)
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        LoanItem.objects.create(loan=loan, block=block, sent_by=histotechnologist)
    assert error.value.__cause__.diag.constraint_name == "archive_release_loan"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("lend_first", [True, False])
def test_a_consultation_return_and_a_loan_of_one_block(
    received_block, supervisor, histotechnologist, outside, lend_first
):
    case, block, identifier = received_block
    loan = new_loan(histotechnologist, case)
    lending = partial(
        loans.send_item, actor=histotechnologist, loan_id=loan.pk, identifier=identifier
    )
    returning = partial(returns.record, **submit(supervisor, case, outside, block.receipt_line))
    in_order(*((lending, returning) if lend_first else (returning, lending)))
    assert LoanItem.objects.exists() is lend_first
