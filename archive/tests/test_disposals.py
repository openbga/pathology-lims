"""Blocks and slides due for disposal, the batch that authorizes their disposal and the record that
it was carried out."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from archive import disposals, loans, selectors, services
from archive.due import due_cases, latest_start
from archive.models import Disposal, DisposalItem, Filing
from cases.days import laboratory_date
from cases.tests.issued import cancel_case
from consultations import return_selectors, returns
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import (
    consultation_type as consultation_type,
)
from consultations.tests.conftest import (
    receiving_location as receiving_location,
)
from consultations.tests.conftest import (
    referring_lab as referring_lab,
)
from consultations.tests.conftest import (
    referring_pathologist as referring_pathologist,
)
from consultations.tests.conftest import (
    referring_site as referring_site,
)
from consultations.tests.return_helpers import cancel, commit_checks, submit
from consultations.tests.return_helpers import mixed as mixed
from consultations.tests.return_helpers import outside as outside
from core.models import AuditEvent
from retention.dates import add_period
from retention.services import place_hold, release_hold

from .conftest import grant_disposal

pytestmark = pytest.mark.django_db

METHOD = "Incineration by the clinical waste contractor"


@pytest.fixture
def received():
    """A receipt ten days ago, so material kept one day from collection is past its date."""
    return timezone.now() - datetime.timedelta(days=10)


def today():
    return laboratory_date(timezone.now())


def due_ids(day=None):
    return {
        (item.kind, item.pk): case.case_id
        for case in due_cases(day or today())
        for item in case.items
    }


def authorize(actor, *cases, method=METHOD):
    return disposals.authorize_disposal(
        actor=actor, case_ids=[case.pk for case in cases], method=method
    )


def record(actor, disposal, day=None):
    disposal.refresh_from_db()
    return disposals.record_disposal(
        actor=actor,
        disposal_id=disposal.pk,
        expected_revision=disposal.revision,
        disposed_on=day or today(),
    )


def actions():
    return [
        event.action
        for event in AuditEvent.objects.filter(action__startswith="archive.disposal").order_by(
            "occurred_at", "id"
        )
    ]


def test_due_material_is_authorized_then_disposed_of_and_leaves_its_box(
    signed, box, due_rules, authorizer, histotechnologist
):
    services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.block_id)
    [case] = due_cases(today())
    assert case.number == signed.case.number
    assert [item.identifier for item in case.items] == [signed.block_id, signed.slide_id]
    collected = signed.case.collected_on
    assert case.retain_until == collected + datetime.timedelta(days=1)
    assert (case.blocks, case.slides) == (1, 1)

    disposal = authorize(authorizer, signed.case)
    assert disposal.method == METHOD
    assert (
        sorted(
            DisposalItem.objects.filter(disposal=disposal).values_list("retain_until", flat=True)
        )
        == [collected + datetime.timedelta(days=1)] * 2
    )
    # Authorized items leave the due list and show as authorized; nothing has left the box yet.
    assert due_cases(today()) == []
    panel = selectors.find(histotechnologist, signed.block_id)
    assert panel.rows[0].status == selectors.AUTHORIZED_LABEL
    contents = selectors.box_page(histotechnologist, box.pk).contents
    assert [row.status for row in contents] == [selectors.AUTHORIZED_LABEL]
    assert selectors.disposal_page(histotechnologist, disposal.pk).status == "authorized"

    disposal = record(histotechnologist, disposal)
    assert (disposal.disposed_by, disposal.disposed_on) == (histotechnologist, today())
    filing = Filing.objects.get(block=signed.block)
    assert filing.ended_by == histotechnologist
    assert filing.removal_reason == disposals.REMOVAL_REASON.format(disposal=disposal.pk)
    page = selectors.disposal_page(histotechnologist, disposal.pk)
    assert (page.status, page.blocks, page.slides, page.can_record) == ("disposed", 1, 1, False)
    assert [row.status for row in selectors.find(histotechnologist, signed.case.number).rows] == [
        selectors.DISPOSED_LABEL,
        selectors.DISPOSED_LABEL,
    ]
    # A disposed item is neither filed nor lent again; its records stay.
    with pytest.raises(ValidationError) as refused:
        services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.block_id)
    assert refused.value.messages == [
        services.DISPOSED.format(identifier=signed.block_id, disposal=disposal.pk)
    ]
    loan = loans.request_loan(
        actor=histotechnologist,
        case_number=signed.case.number,
        requester="Example Oncology Group",
        purpose="Review",
        needed_by=today(),
    )
    loans.authorize_loan(
        actor=histotechnologist,
        loan_id=loan.pk,
        expected_revision=loan.revision,
        borrower="Example Teaching Hospital",
        authorization="Signed form",
        due_on=today(),
    )
    with pytest.raises(ValidationError) as refused:
        loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.slide_id)
    assert "was disposed of" in refused.value.messages[0]
    assert actions() == [disposals.AUTHORIZED, disposals.RECORDED]
    authorized, recorded = AuditEvent.objects.filter(
        action__startswith="archive.disposal"
    ).order_by("occurred_at", "id")
    assert authorized.actor == authorizer
    assert authorized.after == {
        "method": METHOD,
        "disposed_on": None,
        "cancelled": False,
        "blocks": [signed.block.pk],
        "slides": [signed.slide.pk],
        "cases": [signed.case.pk],
    }
    assert recorded.after["disposed_on"] == today().isoformat()
    assert recorded.after["filings_ended"] == [filing.pk]


def test_only_closed_unheld_material_past_its_date_and_in_the_laboratory_is_due(
    signed, due_rules, authorizer, supervisor, histotechnologist
):
    assert set(due_ids()) == {("block", signed.block.pk), ("slide", signed.slide.pk)}
    # Not yet past on the day after collection; past the day after that.
    collected = signed.case.collected_on
    assert due_ids(collected + datetime.timedelta(days=1)) == {}
    assert len(due_ids(collected + datetime.timedelta(days=2))) == 2

    hold = place_hold(actor=supervisor, case_id=signed.case.pk, reason="Records request")
    assert due_ids() == {}
    with pytest.raises(ValidationError) as refused:
        authorize(authorizer, signed.case)
    assert refused.value.message_dict == {
        "cases": [disposals.NOTHING_DUE.format(numbers=signed.case.number)]
    }
    release_hold(actor=supervisor, case_id=signed.case.pk, hold_id=hold.pk, reason="Closed")

    loan = loans.request_loan(
        actor=histotechnologist,
        case_number=signed.case.number,
        requester="Example Oncology Group",
        purpose="Review",
        needed_by=today(),
    )
    loans.authorize_loan(
        actor=histotechnologist,
        loan_id=loan.pk,
        expected_revision=loan.revision,
        borrower="Example Teaching Hospital",
        authorization="Signed form",
        due_on=today(),
    )
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=signed.slide_id)
    assert set(due_ids()) == {("block", signed.block.pk)}

    # A retired rule no longer counts: with no active rule nothing has a date.
    for rule in due_rules:
        rule.is_active = False
        rule.save(update_fields=["is_active"])
    assert due_ids() == {}


def test_material_received_from_a_referring_laboratory_is_never_due(
    mixed, outside, due_rules, authorizer, supervisor
):
    # A received block and a slide received with it, on a cancelled consultation case past its
    # rules: they are owed back to the referring laboratory, so neither is due.
    cancel(supervisor, mixed)
    later = today() + datetime.timedelta(days=400)
    assert due_ids(later) == {}
    with pytest.raises(ValidationError) as refused:
        authorize(authorizer, mixed)
    assert refused.value.message_dict == {
        "cases": [disposals.NOTHING_DUE.format(numbers=mixed.number)]
    }
    # Once returned, an item is away: still never due.
    block, slide, _tissue = return_selectors.options(supervisor, mixed.pk).actionable
    returns.record(**submit(supervisor, mixed, outside, slide))
    commit_checks()
    assert due_ids(later) == {}
    assert not Disposal.objects.exists()


def test_a_cancelled_case_shows_its_material_in_a_disposal(slide_case, due_rules, authorizer):
    # A cancelled case's material is never filed, but it can be disposed of: its Archive panel
    # shows each item's disposal state.
    case, slide = slide_case
    cancel_case(actor=authorizer, case_id=case.pk, reason="Synthetic duplicate order.")
    assert selectors.case_panel(authorizer, case) is None
    authorize(authorizer, case)
    panel = selectors.case_panel(authorizer, case)
    assert panel is not None and not panel.signed_out
    assert {row.status for row in panel.rows} == {selectors.AUTHORIZED_LABEL}


def test_material_of_an_open_case_is_not_due(slide_case, due_rules):
    assert due_ids(today() + datetime.timedelta(days=400)) == {}


def test_recording_checks_each_item_again_and_a_cancelled_batch_releases_them(
    signed, due_rules, authorizer, supervisor, histotechnologist
):
    disposal = authorize(authorizer, signed.case)
    with pytest.raises(ValidationError) as refused:
        authorize(authorizer, signed.case)
    assert "Nothing is due" in refused.value.messages[0]

    place_hold(actor=supervisor, case_id=signed.case.pk, reason="Records request")
    with pytest.raises(ValidationError) as refused:
        record(histotechnologist, disposal)
    assert refused.value.messages == [
        disposals.NOT_DUE.format(identifiers=f"{signed.block_id}, {signed.slide_id}")
    ]
    assert Disposal.objects.get(pk=disposal.pk).recorded_at is None

    disposal.refresh_from_db()
    with pytest.raises(ValidationError) as refused:
        disposals.cancel_disposal(
            actor=authorizer,
            disposal_id=disposal.pk,
            expected_revision=disposal.revision,
            reason="",
        )
    assert "reason" in refused.value.message_dict
    disposals.cancel_disposal(
        actor=authorizer,
        disposal_id=disposal.pk,
        expected_revision=disposal.revision,
        reason="Case placed on a retention hold",
    )
    disposal.refresh_from_db()
    assert disposal.cancelled_by == authorizer
    assert not DisposalItem.objects.filter(disposal=disposal, released=False).exists()
    with pytest.raises(ValidationError) as refused:
        record(histotechnologist, disposal)
    assert refused.value.messages == [disposals.IS_CANCELLED]
    assert actions() == [disposals.AUTHORIZED, disposals.CANCELLED]
    assert AuditEvent.objects.get(action=disposals.CANCELLED).reason == (
        "Case placed on a retention hold"
    )


def test_released_items_can_be_authorized_again(signed, due_rules, authorizer):
    first = authorize(authorizer, signed.case)
    disposals.cancel_disposal(
        actor=authorizer, disposal_id=first.pk, expected_revision=1, reason="Wrong method"
    )
    second = authorize(authorizer, signed.case, method="Returned to the submitter's facility")
    assert DisposalItem.objects.filter(disposal=second).count() == 2


def test_who_may_authorize_record_and_cancel(
    signed, due_rules, authorizer, supervisor, histotechnologist, make_user
):
    # The grant decides who authorizes, not the role: a supervisor without it is refused, and a
    # pathologist holding it may authorize. An account with the grant but no staff role may not.
    with pytest.raises(PermissionDenied):
        authorize(supervisor, signed.case)
    with pytest.raises(PermissionDenied):
        authorize(histotechnologist, signed.case)
    with pytest.raises(PermissionDenied):
        authorize(grant_disposal(make_user("no-role")), signed.case)
    disposal = authorize(grant_disposal(make_user("path-disposer", "pathologist")), signed.case)
    # Recording is bench work: a filer records it, the authorizer only as a supervisor.
    with pytest.raises(PermissionDenied):
        record(make_user("plain-pathologist", "pathologist"), disposal)
    with pytest.raises(PermissionDenied):
        disposals.cancel_disposal(
            actor=histotechnologist, disposal_id=disposal.pk, expected_revision=1, reason="No"
        )
    assert record(authorizer, disposal).disposed_by == authorizer
    assert not AuditEvent.objects.filter(action=disposals.CANCELLED).exists()


def test_the_record_refuses_a_stale_page_a_bad_date_and_a_second_record(
    signed, due_rules, authorizer, histotechnologist
):
    disposal = authorize(authorizer, signed.case)
    with pytest.raises(ValidationError) as refused:
        disposals.record_disposal(
            actor=histotechnologist,
            disposal_id=disposal.pk,
            expected_revision=disposal.revision + 1,
            disposed_on=today(),
        )
    assert refused.value.messages == [disposals.DISPOSAL_CHANGED]
    with pytest.raises(ValidationError) as refused:
        record(histotechnologist, disposal, today() + datetime.timedelta(days=1))
    assert refused.value.message_dict == {"disposed_on": [disposals.FUTURE]}
    with pytest.raises(ValidationError) as refused:
        record(histotechnologist, disposal, today() - datetime.timedelta(days=1))
    assert refused.value.message_dict == {"disposed_on": [disposals.BEFORE_AUTHORIZED]}
    with pytest.raises(ValidationError) as refused:
        disposals.record_disposal(
            actor=histotechnologist,
            disposal_id=disposal.pk,
            expected_revision=disposal.revision,
            disposed_on="2026-12-01",
        )
    assert refused.value.message_dict == {"disposed_on": ["Enter a date."]}
    record(histotechnologist, disposal)
    disposal.refresh_from_db()
    with pytest.raises(ValidationError) as refused:
        disposals.cancel_disposal(
            actor=authorizer,
            disposal_id=disposal.pk,
            expected_revision=disposal.revision,
            reason="Too late",
        )
    assert refused.value.messages == [disposals.IS_RECORDED]


def test_the_batch_takes_cases_and_a_method(signed, due_rules, authorizer):
    for case_ids, field in (([], "cases"), (["1"], "cases"), ([0], "cases")):
        with pytest.raises(ValidationError) as refused:
            disposals.authorize_disposal(actor=authorizer, case_ids=case_ids, method=METHOD)
        assert field in refused.value.message_dict
    with pytest.raises(ValidationError) as refused:
        disposals.authorize_disposal(
            actor=authorizer, case_ids=list(range(1, disposals.MAX_CASES + 2)), method=METHOD
        )
    assert refused.value.message_dict == {"cases": [disposals.TOO_MANY]}
    for method in ("  ", "x" * 161):
        with pytest.raises(ValidationError) as refused:
            authorize(authorizer, signed.case, method=method)
        assert "method" in refused.value.message_dict
    assert not Disposal.objects.exists()


def test_the_database_keeps_a_disposal_and_its_items(signed, due_rules, authorizer):
    disposal = authorize(authorizer, signed.case)
    item = DisposalItem.objects.filter(disposal=disposal).first()
    for change in (
        lambda: Disposal.objects.filter(pk=disposal.pk).update(method="Changed"),
        lambda: Disposal.objects.filter(pk=disposal.pk).delete(),
        lambda: DisposalItem.objects.filter(pk=item.pk).update(released=True),
        lambda: DisposalItem.objects.filter(pk=item.pk).update(
            retain_until=datetime.date(2000, 1, 1)
        ),
        lambda: DisposalItem.objects.filter(pk=item.pk).delete(),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change()


@pytest.mark.parametrize(
    ("amount", "unit"), [(1, "days"), (30, "days"), (1, "months"), (6, "months"), (2, "years")]
)
def test_the_latest_start_is_exact_for_every_day_of_a_leap_year(amount, unit):
    rule = type("Rule", (), {"amount": amount, "unit": unit})()
    day = datetime.date(2028, 1, 1)
    while day.year == 2028:
        last = latest_start(rule, day)
        assert add_period(last, amount, unit) < day
        assert add_period(last + datetime.timedelta(days=1), amount, unit) >= day
        day += datetime.timedelta(days=1)
