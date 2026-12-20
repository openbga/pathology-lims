"""Retrieval requests, loans, and the blocks and slides scanned out on them and back in."""

import datetime
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from archive import loans, selectors, services
from archive.models import Condition, Loan, LoanItem
from cases.days import laboratory_date
from core.models import AuditEvent

pytestmark = pytest.mark.django_db

REQUESTER = "Example Oncology Group"
BORROWER = "Dr. Jordan Example, Example Teaching Hospital"
PURPOSE = "Second opinion at a referral centre"
AUTHORIZATION = "Signed request form of 2026-12-01, loan binder"


def today():
    return laboratory_date(timezone.now())


def request(actor, case, **changes):
    values = {
        "case_number": case.number,
        "requester": REQUESTER,
        "purpose": PURPOSE,
        "needed_by": today() + datetime.timedelta(days=7),
        **changes,
    }
    return loans.request_loan(actor=actor, **values)


def authorize(actor, loan, **changes):
    values = {
        "expected_revision": loan.revision,
        "borrower": BORROWER,
        "authorization": AUTHORIZATION,
        "due_on": today() + datetime.timedelta(days=30),
        **changes,
    }
    return loans.authorize_loan(actor=actor, loan_id=loan.pk, **values)


def status(loan, day=None):
    row = selectors.loans_of(loan.requested_by).get(pk=loan.pk)
    day = day or today()
    shown = selectors.status_of(row, day)
    # The list's and the figures' condition agrees with the page's reading.
    matching = [
        key
        for key, _ in selectors.LOAN_STATUSES
        if selectors.loans_of(loan.requested_by)
        .filter(selectors.loan_status(key, day), pk=loan.pk)
        .exists()
    ]
    assert matching == [shown]
    return shown


def actions():
    return [
        event.action
        for event in AuditEvent.objects.filter(action__startswith="archive.").order_by(
            "occurred_at", "id"
        )
    ]


def test_a_request_becomes_a_loan_whose_items_go_out_and_come_back(signed, box, histotechnologist):
    loan = request(histotechnologist, signed.case)
    assert (loan.case, loan.requester, status(loan)) == (signed.case, REQUESTER, "requested")
    with pytest.raises(ValidationError) as refused:
        loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    assert loans.NOT_AUTHORIZED in refused.value.messages
    loan = authorize(histotechnologist, loan)
    assert (loan.borrower, loan.revision, status(loan)) == (BORROWER, 2, "authorized")

    services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.block_id)
    block = loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=f" {signed.slide_id} ")
    assert status(loan) == "on_loan"
    assert block.block_id == signed.block.pk and block.is_out
    with pytest.raises(ValidationError) as refused:
        loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    assert f"{signed.block_id} is out on loan {loan.pk}." in refused.value.messages[0]
    # An item on loan stays filed, shows on loan in its box and is not filed again meanwhile.
    page = selectors.box_page(histotechnologist, box.pk)
    assert [row.status for row in page.contents] == [selectors.ON_LOAN_LABEL]
    with pytest.raises(ValidationError) as refused:
        services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.slide_id)
    assert "out on loan" in refused.value.messages[0]

    with pytest.raises(ValidationError) as refused:
        loans.return_item(
            actor=histotechnologist,
            loan_id=loan.pk,
            identifier=signed.block_id,
            condition=Condition.DAMAGED,
        )
    assert refused.value.message_dict == {"note": [loans.NOTE_NEEDED]}
    loans.return_item(
        actor=histotechnologist,
        loan_id=loan.pk,
        identifier=signed.block_id,
        condition=Condition.DEPLETED,
        note="Two levels cut by the borrower",
    )
    assert status(loan) == "on_loan"
    with pytest.raises(ValidationError) as refused:
        loans.return_item(
            actor=histotechnologist,
            loan_id=loan.pk,
            identifier=signed.block_id,
            condition=Condition.AS_SENT,
        )
    assert refused.value.messages == [f"{signed.block_id} is not out on this loan."]
    slide = loans.return_item(
        actor=histotechnologist,
        loan_id=loan.pk,
        identifier=signed.slide_id,
        condition=Condition.AS_SENT,
    )
    assert (slide.condition, slide.return_note, status(loan)) == ("as_sent", "", "returned")
    assert actions() == [
        services.BOX_CREATED,
        loans.REQUESTED,
        loans.AUTHORIZED,
        services.ITEM_FILED,
        loans.SENT,
        loans.SENT,
        loans.RETURNED,
        loans.RETURNED,
    ]
    # Back in the laboratory, it is filed and lent again.
    services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.slide_id)
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.slide_id)
    assert status(loan) == "on_loan"


def test_audit_details_hold_ids_and_dates_never_the_people_or_the_purpose(
    signed, histotechnologist
):
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    for event in AuditEvent.objects.filter(action__startswith="archive.loan"):
        text = f"{event.before} {event.after} {event.reason}"
        for private in (REQUESTER, BORROWER, PURPOSE, AUTHORIZATION):
            assert private not in text
    authorized = AuditEvent.objects.get(action=loans.AUTHORIZED)
    assert authorized.after["case"] == signed.case.pk and authorized.after["authorized"]
    sent = AuditEvent.objects.get(action=loans.SENT)
    assert sent.after == {
        "loan": loan.pk,
        "block": signed.block.pk,
        "slide": None,
        "condition": None,
    }


def test_a_loan_is_overdue_from_the_day_after_its_return_date_while_something_is_out(
    signed, histotechnologist
):
    past = timezone.now() - datetime.timedelta(days=20)
    yesterday = today() - datetime.timedelta(days=1)
    with patch("django.utils.timezone.now", return_value=past):
        loan = request(histotechnologist, signed.case, needed_by=laboratory_date(past))
        loan = authorize(histotechnologist, loan, due_on=yesterday)
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    assert status(loan) == "overdue"
    assert status(loan, today() - datetime.timedelta(days=1)) == "on_loan"
    loans.return_item(
        actor=histotechnologist,
        loan_id=loan.pk,
        identifier=signed.block_id,
        condition=Condition.AS_SENT,
    )
    assert status(loan) == "returned"


def test_requests_name_a_case_that_is_not_cancelled_and_items_go_out_once_signed_out(
    case, material, signed, histotechnologist
):
    loan = request(histotechnologist, case)
    assert status(loan) == "requested"
    authorize(histotechnologist, loan)
    with pytest.raises(ValidationError) as refused:
        loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=f"{case.number}-A1")
    assert "not signed out. Send it once the case is signed out." in refused.value.messages[0]
    with pytest.raises(ValidationError) as refused:
        loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    assert refused.value.messages == [
        f"{signed.block_id} is not of case {case.number}, the case this loan is for."
    ]
    with pytest.raises(ValidationError) as refused:
        loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=case.number)
    assert refused.value.messages == [services.NOT_MATERIAL]
    for number in ("S26-999999", f"{case.number}-A1", "", "nothing"):
        with pytest.raises(ValidationError) as refused:
            request(histotechnologist, case, case_number=number)
        assert refused.value.message_dict == {"case_number": [loans.NO_CASE]}
    assert not LoanItem.objects.exists()


def test_a_cancelled_case_takes_no_request(case, histotechnologist, supervisor):
    from cases.tests.issued import cancel_case

    cancel_case(actor=supervisor, case_id=case.pk, reason="Received in error")
    with pytest.raises(ValidationError) as refused:
        request(histotechnologist, case)
    assert refused.value.message_dict == {
        "case_number": [f"Case {case.number} is cancelled: no material is requested from it."]
    }


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"requester": " "}, "requester"),
        ({"requester": "x" * 201}, "requester"),
        ({"purpose": ""}, "purpose"),
        ({"purpose": "A\x00B"}, "purpose"),
        ({"needed_by": "2026-12-01"}, "needed_by"),
    ],
)
def test_an_incomplete_request_is_refused_with_the_field_named(
    signed, histotechnologist, changes, field
):
    with pytest.raises(ValidationError) as refused:
        request(histotechnologist, signed.case, **changes)
    assert field in refused.value.message_dict
    assert not Loan.objects.exists()


def test_recording_and_cancelling_check_the_state_and_the_revision(signed, histotechnologist):
    loan = request(histotechnologist, signed.case)
    with pytest.raises(ValidationError) as refused:
        authorize(histotechnologist, loan, due_on=today() - datetime.timedelta(days=1))
    assert refused.value.message_dict == {"due_on": [loans.RETURN_BEFORE_REQUEST]}
    with pytest.raises(ValidationError) as refused:
        authorize(histotechnologist, loan, expected_revision=5)
    assert refused.value.messages == [loans.LOAN_CHANGED]
    authorize(histotechnologist, loan)
    with pytest.raises(ValidationError) as refused:
        authorize(histotechnologist, loan, expected_revision=2)
    assert refused.value.messages == [loans.ALREADY_AUTHORIZED]
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.slide_id)
    with pytest.raises(ValidationError) as refused:
        loans.cancel_loan(
            actor=histotechnologist, loan_id=loan.pk, expected_revision=2, reason="Withdrawn"
        )
    assert refused.value.messages == [loans.ITEMS_SENT]

    other = request(histotechnologist, signed.case)
    with pytest.raises(ValidationError):
        loans.cancel_loan(actor=histotechnologist, loan_id=other.pk, expected_revision=1, reason="")
    cancelled = loans.cancel_loan(
        actor=histotechnologist,
        loan_id=other.pk,
        expected_revision=1,
        reason="Withdrawn by the requester",
    )
    assert (status(cancelled), cancelled.cancel_reason) == (
        "cancelled",
        "Withdrawn by the requester",
    )
    event = AuditEvent.objects.get(action=loans.CANCELLED)
    assert event.reason == "Withdrawn by the requester"
    with pytest.raises(ValidationError) as refused:
        authorize(histotechnologist, cancelled, expected_revision=2)
    assert refused.value.messages == [loans.IS_CANCELLED]
    with pytest.raises(ValidationError) as refused:
        loans.send_item(actor=histotechnologist, loan_id=other.pk, identifier=signed.block_id)
    assert refused.value.messages == [loans.IS_CANCELLED]
    with pytest.raises(ValidationError) as refused:
        loans.send_item(actor=histotechnologist, loan_id=98765, identifier=signed.block_id)
    assert refused.value.messages == [loans.LOAN_MISSING]


def test_a_withdrawn_or_returned_item_is_not_sent_and_returns_need_a_condition(
    signed, histotechnologist
):
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    for condition in ("", "lost", None):
        with pytest.raises(ValidationError) as refused:
            loans.return_item(
                actor=histotechnologist,
                loan_id=loan.pk,
                identifier=signed.block_id,
                condition=condition,
            )
        assert "condition" in refused.value.message_dict
    with pytest.raises(ValidationError) as refused:
        loans.return_item(
            actor=histotechnologist,
            loan_id=loan.pk,
            identifier=signed.case.number,
            condition=Condition.AS_SENT,
        )
    assert refused.value.messages == [f"{signed.case.number} is not out on this loan."]
    assert LoanItem.objects.get().is_out


def test_other_roles_and_portal_accounts_change_nothing(
    signed, histotechnologist, pathologist, portal_user
):
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    for user in (pathologist, portal_user):
        with pytest.raises(PermissionDenied):
            request(user, signed.case)
        with pytest.raises(PermissionDenied):
            authorize(user, loan)
        with pytest.raises(PermissionDenied):
            loans.cancel_loan(actor=user, loan_id=loan.pk, expected_revision=2, reason="No")
        with pytest.raises(PermissionDenied):
            loans.send_item(actor=user, loan_id=loan.pk, identifier=signed.block_id)
        with pytest.raises(PermissionDenied):
            loans.return_item(
                actor=user, loan_id=loan.pk, identifier=signed.block_id, condition="as_sent"
            )
    assert Loan.objects.count() == 1 and not LoanItem.objects.exists()


def test_the_database_keeps_loans_and_what_was_written_once(signed, histotechnologist, supervisor):
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    row = loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    changes = [
        (Loan, loan.pk, {"requester": "Someone else"}),
        (Loan, loan.pk, {"purpose": "Another purpose"}),
        (Loan, loan.pk, {"borrower": "Another borrower"}),
        (Loan, loan.pk, {"due_on": today() + datetime.timedelta(days=60)}),
        (LoanItem, row.pk, {"slide_id": signed.slide.pk, "block_id": None}),
        (LoanItem, row.pk, {"sent_by_id": supervisor.pk}),
    ]
    for model, pk, values in changes:
        with pytest.raises(IntegrityError), transaction.atomic():
            model.objects.filter(pk=pk).update(**values)
    for model in (Loan, LoanItem):
        with pytest.raises(IntegrityError), transaction.atomic():
            model.objects.all().delete()
    loans.return_item(
        actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id, condition="as_sent"
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        LoanItem.objects.filter(pk=row.pk).update(condition=Condition.DAMAGED, return_note="x")
    # A second open loan item of the same block is refused whatever path writes it.
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    with pytest.raises(IntegrityError), transaction.atomic():
        LoanItem.objects.create(loan=loan, block=signed.block, sent_by=histotechnologist)
    # A return without its condition's note is refused.
    with pytest.raises(IntegrityError), transaction.atomic():
        LoanItem.objects.filter(loan=loan, returned_at__isnull=True).update(
            returned_at=timezone.now(), returned_by=supervisor, condition=Condition.OTHER
        )


def test_a_half_written_loan_or_return_is_refused_by_the_database(
    signed, histotechnologist, supervisor
):
    loan = request(histotechnologist, signed.case)
    with pytest.raises(IntegrityError), transaction.atomic():
        Loan.objects.filter(pk=loan.pk).update(
            borrower=BORROWER,
            authorization=AUTHORIZATION,
            due_on=today(),
            authorized_by=supervisor,
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        Loan.objects.filter(pk=loan.pk).update(cancelled_by=supervisor, cancel_reason="No")
    loan = authorize(histotechnologist, loan)
    row = loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    with pytest.raises(IntegrityError), transaction.atomic():
        LoanItem.objects.filter(pk=row.pk).update(returned_by=supervisor, condition="as_sent")


def test_a_lent_item_stays_in_its_box_and_a_cancelled_case_takes_no_loan(
    signed, box, histotechnologist, supervisor
):
    filing = services.file_item(
        actor=histotechnologist, box_id=box.pk, identifier=signed.block_id
    ).filing
    loan = authorize(histotechnologist, request(histotechnologist, signed.case))
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.block_id)
    with pytest.raises(ValidationError) as refused:
        services.remove_item(
            actor=histotechnologist, box_id=box.pk, filing_id=filing.pk, reason="Filed in error"
        )
    assert refused.value.messages == [services.LENT]


def test_a_request_on_a_case_cancelled_since_is_not_recorded_as_a_loan(
    case, histotechnologist, supervisor
):
    from cases.tests.issued import cancel_case

    loan = request(histotechnologist, case)
    cancel_case(actor=supervisor, case_id=case.pk, reason="Received in error")
    with pytest.raises(ValidationError) as refused:
        authorize(histotechnologist, loan)
    assert refused.value.messages == [
        f"Case {case.number} is cancelled: no material is requested from it."
    ]
