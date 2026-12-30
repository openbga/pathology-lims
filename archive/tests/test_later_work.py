"""Later work on a signed-out case and the loans and disposals of its material refuse each other: a
send-out, an order for further work, its outputs and a consultation return on one side, a loan and a
disposal on the other."""

import datetime
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Exists
from django.utils import timezone

from archive import disposals, loans, services
from archive.due import due_cases
from archive.guards import DISPOSED, ON_LOAN
from archive.models import Condition, DisposalItem, LoanItem
from further_work import selectors as work
from further_work import services as orders
from further_work.models import Kind, Order
from further_work.status import outstanding
from further_work.tests.test_domain import action, placement
from further_work.tests.test_panels import panel as panel
from further_work.tests.test_panels import requested
from histology.models import slide_label
from histology.tests.test_staining_services import done
from referrals import dispatch, returns
from referrals import dispatch_selectors as sendouts
from referrals.models import Dispatch
from referrals.tests.test_dispatch import decision, immediate, scanning, sending
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from reports.models import ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.further_addenda import complete, issue

from .later_work import (
    BORROWER,
    authorize,
    before_the_rules,
    bring_back,
    dispose,
    lend,
    new_loan,
    record,
    today,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def received():
    """A receipt ten days ago, so material kept one day from collection is past its date."""
    return timezone.now() - datetime.timedelta(days=10)


@pytest.fixture
def target(signed):
    return ReportVersion.objects.get()


def order(signer, signed, *, slide=False, **changes):
    """An unstained slide ordered from the signed case's block, or from its slide."""
    values = {
        "source": f"slide:{signed.slide.pk}" if slide else f"block:{signed.block.pk}",
        "kind": Kind.UNSTAINED,
        "revision_id": None,
        "target_id": ReportVersion.objects.get().pk,
        **changes,
    }
    return placement(signed.case, signed.slide, signer, **values)


def act(actor, request, name, **fields):
    return getattr(orders, name)(**action(actor, request, name), **fields)


def offered(signer, signed):
    choices = work.options(signer, signed.case.pk)
    return {row.key.split(":")[0] for row in choices.sources}


def unavailable(actor, signed):
    page = sendouts.options(actor, signed.case.pk)
    return {row.key.split(":")[0]: row.unavailable for row in page.items}


def refused(change, *, text=None, code=None):
    """`change` is refused by the service, before the database has to."""
    with pytest.raises(ValidationError) as error, transaction.atomic():
        change()
    if text:
        assert text in " ".join(error.value.messages)
    if code:
        assert error.value.code == code
    return error.value


def due(signed):
    return {item.kind for case in due_cases(today()) for item in case.items}


# --- Lent or disposed of: later work is refused ---


@pytest.mark.parametrize("condition", [Condition.AS_SENT, Condition.DAMAGED, Condition.DEPLETED])
def test_a_lent_block_is_unavailable_until_its_return_whatever_its_condition(
    signed, signer, histotechnologist, outside, condition
):
    bench = histotechnologist
    assert offered(signer, signed) == {"block", "slide"}
    loan = lend(bench, signed.case, signed.block_id)
    # The slide was cut from the block, so an order from it needs the block too.
    assert offered(signer, signed) == set()
    assert unavailable(bench, signed) == {"block": ON_LOAN, "slide": ""}
    page = sendouts.options(bench, signed.case.pk)
    assert BORROWER not in repr(page) + repr(work.options(signer, signed.case.pk))
    refused(lambda: orders.place(**order(signer, signed)), code="changed")
    refused(lambda: orders.place(**order(signer, signed, slide=True)), code="changed")
    refused(
        lambda: dispatch.send(**sending(bench, signed.case, outside, signed.block)),
        text="Choose only available",
    )
    dispatch.send(**sending(bench, signed.case, outside, signed.slide))

    bring_back(bench, loan, signed.block_id, condition=condition)
    assert offered(signer, signed) == {"block"}
    assert orders.place(**order(signer, signed)).block_id == signed.block.pk


def test_a_lent_slide_leaves_its_block_available(signed, signer, histotechnologist, outside):
    lend(histotechnologist, signed.case, signed.slide_id)
    assert offered(signer, signed) == {"block"}
    assert unavailable(histotechnologist, signed) == {"block": "", "slide": ON_LOAN}
    refused(lambda: orders.place(**order(signer, signed, slide=True)), code="changed")
    refused(lambda: dispatch.send(**sending(histotechnologist, signed.case, outside, signed.slide)))
    assert orders.place(**order(signer, signed))


def test_disposed_material_takes_no_later_work(
    signed, signer, due_rules, authorizer, histotechnologist, outside
):
    disposal = authorize(authorizer, signed.case)
    # An authorized disposal leaves its items free until it is carried out.
    assert offered(signer, signed) == {"block", "slide"}
    assert unavailable(histotechnologist, signed) == {"block": "", "slide": ""}
    record(histotechnologist, disposal)
    assert offered(signer, signed) == set()
    assert unavailable(histotechnologist, signed) == {"block": DISPOSED, "slide": DISPOSED}
    refused(lambda: orders.place(**order(signer, signed)), code="changed")
    for item in (signed.block, signed.slide):
        refused(lambda item=item: dispatch.send(**sending(authorizer, signed.case, outside, item)))
    assert not Order.objects.exists() and not Dispatch.objects.exists()


def test_a_panel_leaves_out_lent_material(signed, signer, panel, histotechnologist, target):
    chosen = requested(signed.case, signed.slide, signer, panel, target_id=target.pk)
    loan = lend(histotechnologist, signed.case, signed.block_id)
    refused(lambda: orders.place_panel(**chosen), code="changed")
    assert work.options(signer, signed.case.pk).panels == ()
    bring_back(histotechnologist, loan, signed.block_id)
    placed = orders.place_panel(
        **requested(signed.case, signed.slide, signer, panel, target_id=target.pk)
    )
    assert len(placed) == 2


def test_open_forms_are_refused_once_their_item_is_lent(signed, signer, histotechnologist, outside):
    bench = histotechnologist
    send = sending(bench, signed.case, outside, signed.block)
    place = order(signer, signed)
    other = order(signer, signed, slide=True)
    loan = lend(bench, signed.case, signed.block_id)
    refused(lambda: dispatch.send(**send))
    refused(lambda: orders.place(**place), code="changed")
    refused(lambda: orders.place(**other), code="changed")
    bring_back(bench, loan, signed.block_id)
    # The exact retry of a saved order still answers with it after its source is lent.
    saved = orders.place(**(place := order(signer, signed)))
    act(signer, saved, "cancel", reason="Synthetic change of plan.")
    lend(bench, signed.case, signed.block_id, loan=loan)
    assert orders.place(**place) == saved


@pytest.mark.parametrize("slide", [False, True])
def test_a_completed_order_is_reopened_only_while_its_material_is_here(
    signed, signer, histotechnologist, slide
):
    bench = histotechnologist
    request = orders.place(**order(signer, signed, slide=slide))
    act(bench, request, "produce")
    stale = action(signer, request, "invalidate")
    # A completed order keeps nothing from a loan.
    loan = lend(bench, signed.case, signed.block_id)
    refused(lambda: orders.invalidate(**stale, reason="Again."), code="changed")
    page = work.detail(signer, signed.case.pk, request.pk)
    assert page.blocked == work.LENT.format("reopening this order") and page.tokens == {}
    # It can still be reported.
    assert page.completion_id and page.status == "Awaiting addendum"
    bring_back(bench, loan, signed.block_id)
    act(signer, request, "invalidate", reason="Check a fresh output.")
    assert outstanding().get() == request


# --- Needed by an order: no loan, no disposal ---


def test_an_outstanding_order_keeps_its_block_from_a_loan_and_disposal(
    signed, signer, box, due_rules, authorizer, histotechnologist
):
    bench = histotechnologist
    assert due(signed) == {"block", "slide"}
    request = orders.place(**order(signer, signed))
    number = f"{signed.case.number}-FWORK-1"
    loan = new_loan(bench, signed.case)
    error = refused(lambda: lend(bench, signed.case, signed.block_id, loan=loan))
    assert error.message_dict == {
        "identifier": [loans.NEEDED.format(identifier=signed.block_id, order=number)]
    }
    # The slide is not needed, and an order does not stop filing.
    lend(bench, signed.case, signed.slide_id, loan=loan)
    services.file_item(actor=bench, box_id=box.pk, identifier=signed.block_id)
    assert due(signed) == set()
    refused(lambda: authorize(authorizer, signed.case), text="Nothing is due")
    bring_back(bench, loan, signed.slide_id)
    assert due(signed) == {"slide"}

    act(signer, request, "cancel", reason="Synthetic change of plan.")
    assert due(signed) == {"block", "slide"}
    lend(bench, signed.case, signed.block_id, loan=loan)


def test_an_order_from_a_slide_keeps_the_slide_and_its_block(
    signed, signer, due_rules, histotechnologist, outside
):
    bench = histotechnologist
    orders.place(**order(signer, signed, slide=True))
    loan = new_loan(bench, signed.case)
    for identifier in (signed.block_id, signed.slide_id):
        refused(
            lambda identifier=identifier: lend(bench, signed.case, identifier, loan=loan),
            text=f"is needed for {signed.case.number}-FWORK-1",
        )
    assert due(signed) == set()
    assert unavailable(bench, signed) == dict.fromkeys(("block", "slide"), "In use for other work")
    refused(lambda: dispatch.send(**sending(bench, signed.case, outside, signed.block)))


def test_a_completed_order_keeps_its_block_from_disposal_until_it_is_reported(
    signed, signer, due_rules, histotechnologist, target, synthetic_pdf
):
    completion = complete(signer, histotechnologist, signed.case, target)
    assert due(signed) == {"slide"}
    issue(signer, signed.case, target, completion.pk)
    assert due(signed) == {"block", "slide"}


def test_an_order_placed_after_the_authorization_stops_the_disposal(
    signed, signer, due_rules, authorizer, histotechnologist
):
    disposal = authorize(authorizer, signed.case)
    request = orders.place(**order(signer, signed))
    refused(
        lambda: record(histotechnologist, disposal),
        text=disposals.NOT_DUE.format(identifiers=signed.block_id),
    )
    act(signer, request, "cancel", reason="Synthetic change of plan.")
    assert record(histotechnologist, disposal).recorded_at


def test_an_order_completed_before_sign_out_holds_nothing(
    slide_case, signer, he, due_rules, histotechnologist
):
    from histology.models import block_label
    from histology.tests.test_further_work import place, produce
    from reports.tests.conftest import sign

    case, slide = slide_case
    request = place(signer, case, slide, Kind.RECUT, he)
    output = produce(histotechnologist, request)
    done(histotechnologist, case, output)
    sign(signer, case)
    letter = slide.part.designator
    lend(
        histotechnologist,
        case,
        block_label(case.number, letter, slide.block.number),
        slide_label(case.number, letter, slide.block.number, slide.number),
    )
    assert {item.pk for found in due_cases(today()) for item in found.items} == {output.pk}


# --- The block of a named slide and send-outs ---


def test_after_sign_out_a_slide_is_ordered_from_only_while_its_block_is_here(
    signed, signer, histotechnologist, outside, inside
):
    bench = histotechnologist
    request = orders.place(**order(signer, signed, slide=True))
    act(bench, request, "produce")
    place = order(signer, signed, slide=True)
    stale = action(signer, request, "invalidate")
    sent = dispatch.send(**sending(bench, signed.case, outside, signed.block))
    assert offered(signer, signed) == set()
    refused(lambda: orders.place(**place), code="changed")
    refused(lambda: orders.invalidate(**stale, reason="Again."), code="changed")
    assert "send-out" in work.detail(signer, signed.case.pk, request.pk).blocked
    returns.scan(**scanning(bench, sent, inside))
    assert offered(signer, signed) == {"block", "slide"}
    act(signer, request, "invalidate", reason="Check a fresh output.")


def test_before_sign_out_a_slide_is_still_ordered_while_its_block_is_out(
    slide_case, signer, histotechnologist, outside
):
    case, slide = slide_case
    dispatch.send(**sending(histotechnologist, case, outside, slide.block))
    choices = work.options(signer, case.pk)
    assert [row.key for row in choices.sources] == [f"slide:{slide.pk}"]


# --- Records that already conflict ---


@pytest.mark.parametrize("slide", [False, True])
def test_an_order_whose_block_was_already_lent_takes_no_output_but_goes_on(
    signed, signer, histotechnologist, monkeypatch, slide
):
    bench = histotechnologist
    request = orders.place(
        **order(
            signer,
            signed,
            slide=slide,
            kind=Kind.LEVEL,
            revision_id=signed.slide.stain_revision_id,
        )
    )
    made = orders.place(
        **order(
            signer,
            signed,
            slide=slide,
            kind=Kind.LEVEL,
            revision_id=signed.slide.stain_revision_id,
        )
    )
    act(bench, made, "produce")
    stale = action(bench, request, "produce")
    monkeypatch.setattr(loans, "needed", lambda *args: {})
    loan = before_the_rules(lambda: lend(bench, signed.case, signed.block_id))

    page = work.detail(bench, signed.case.pk, request.pk)
    assert page.blocked == work.LENT.format("recording an output") and page.next_output == ""
    assert page.tokens == {}
    refused(lambda: orders.produce(**stale), code="changed")
    # The output already recorded is still stained and checked, and the order cancelled as before.
    act(bench, made, "stain")
    act(bench, made, "check")
    act(signer, request, "cancel", reason="The block is on loan.")
    assert not outstanding().exists()
    bring_back(bench, loan, signed.block_id)


def test_an_order_whose_block_was_already_disposed_of_says_so(
    signed, signer, due_rules, authorizer, histotechnologist
):
    bench = histotechnologist
    waiting = orders.place(**order(signer, signed))
    finished = orders.place(**order(signer, signed))
    act(bench, finished, "produce")
    block = {"block": signed.block, "retain_until": today()}

    def disposal():
        from archive.models import Disposal

        row = Disposal.objects.create(method="Incineration", authorized_by=authorizer)
        DisposalItem.objects.create(disposal=row, **block)
        row.disposed_by, row.disposed_on, row.recorded_at = bench, today(), timezone.now()
        row.save()

    before_the_rules(disposal)
    page = work.detail(bench, signed.case.pk, waiting.pk)
    assert page.blocked == "The source material was disposed of. Cancel this order."
    assert page.tokens == {}
    page = work.detail(signer, signed.case.pk, finished.pk)
    assert "disposed of" in page.blocked and page.tokens == {} and page.completion_id
    act(signer, waiting, "cancel", reason="The block was disposed of.")


@pytest.mark.parametrize("change", ["return", "correct", "cancel", "void"])
def test_a_send_out_of_a_lent_block_can_still_be_ended(
    signed, histotechnologist, outside, inside, monkeypatch, change
):
    bench = histotechnologist
    loan = lend(bench, signed.case, signed.block_id)
    monkeypatch.setattr(sendouts, "gone", lambda *args: {})
    request = before_the_rules(
        lambda: dispatch.send(**sending(bench, signed.case, outside, signed.block))
    )
    monkeypatch.undo()
    if change == "return":
        assert returns.scan(**scanning(bench, request, inside)).outcome == "matched"
    elif change == "correct":
        dispatch.correct(
            **decision(bench, request, "correct"),
            test="Synthetic study",
            sent_on=today(),
            carrier="Another courier",
            tracking_number="7",
        )
    else:
        getattr(dispatch, change)(**decision(bench, request, change))
    immediate()
    bring_back(bench, loan, signed.block_id)
    assert LoanItem.objects.get().returned_at


# --- The database refuses the same conflicts ---


NOTHING = Exists(LoanItem.objects.none())


def database_refuses(change, rule):
    """The services' own checks are switched off, so the change reaches the trigger `rule`."""
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        change()
    assert error.value.__cause__.diag.constraint_name == rule


def test_the_database_refuses_later_work_on_lent_material(
    signed, signer, histotechnologist, outside, monkeypatch
):
    bench = histotechnologist
    finished = orders.place(**order(signer, signed, slide=True))
    act(bench, finished, "produce")
    lend(bench, signed.case, signed.block_id)
    monkeypatch.setattr(sendouts, "gone", lambda *args: {})
    database_refuses(
        lambda: dispatch.send(**sending(bench, signed.case, outside, signed.block)),
        "archive_work_dispatch",
    )
    for name in ("is_gone", "is_on_loan"):
        monkeypatch.setattr(work, name, lambda *args: NOTHING)
    for slide in (False, True):
        database_refuses(
            lambda slide=slide: orders.place(**order(signer, signed, slide=slide)),
            "archive_work_order",
        )
    database_refuses(
        lambda: act(signer, finished, "invalidate", reason="Again."), "archive_work_step"
    )


def test_the_database_refuses_an_order_from_a_slide_whose_block_is_out(
    signed, signer, histotechnologist, outside, monkeypatch
):
    bench = histotechnologist
    finished = orders.place(**order(signer, signed, slide=True))
    act(bench, finished, "produce")
    dispatch.send(**sending(bench, signed.case, outside, signed.block))
    monkeypatch.setattr(work.guards, "is_out", lambda *args: NOTHING)
    database_refuses(
        lambda: orders.place(**order(signer, signed, slide=True)), "archive_work_order"
    )
    database_refuses(
        lambda: act(signer, finished, "invalidate", reason="Again."), "archive_work_step"
    )


def test_the_database_refuses_later_work_on_disposed_material(
    signed, signer, due_rules, authorizer, histotechnologist, outside, monkeypatch
):
    bench = histotechnologist
    dispose(authorizer, bench, signed.case)
    monkeypatch.setattr(work, "is_gone", lambda *args: NOTHING)
    monkeypatch.setattr(sendouts, "gone", lambda *args: {})
    for slide in (False, True):
        database_refuses(
            lambda slide=slide: orders.place(**order(signer, signed, slide=slide)),
            "archive_work_order",
        )
    for item in (signed.block, signed.slide):
        database_refuses(
            lambda item=item: dispatch.send(**sending(bench, signed.case, outside, item)),
            "archive_work_dispatch",
        )


def test_the_migration_is_reversed_and_applied_over_records_that_conflict(
    signed, signer, histotechnologist, outside, inside, monkeypatch
):
    bench = histotechnologist
    rules = import_module("archive.migrations.0007_material_rules")

    def run(sql):
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute(sql)
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")

    request = orders.place(**order(signer, signed, slide=True))
    monkeypatch.setattr(loans, "needed", lambda *args: {})
    monkeypatch.setattr(sendouts, "gone", lambda *args: {})
    monkeypatch.setattr(sendouts, "_busy", lambda *args: set())
    run(rules.DROP)
    loan = lend(bench, signed.case, signed.block_id)
    sent = dispatch.send(**sending(bench, signed.case, outside, signed.block))
    run(rules.CREATE)
    monkeypatch.undo()
    assert LoanItem.objects.get().returned_at is None and Dispatch.objects.get() == sent
    returns.scan(**scanning(bench, sent, inside))
    act(signer, request, "cancel", reason="The block is on loan.")
    bring_back(bench, loan, signed.block_id)
    assert offered(signer, signed) == {"block", "slide"}


def test_the_database_refuses_a_new_output_from_lent_material(
    signed, signer, histotechnologist, monkeypatch
):
    request = orders.place(**order(signer, signed))
    monkeypatch.setattr(loans, "needed", lambda *args: {})
    before_the_rules(lambda: lend(histotechnologist, signed.case, signed.block_id))
    monkeypatch.setattr(work, "is_on_loan", lambda *args: NOTHING)
    database_refuses(lambda: act(histotechnologist, request, "produce"), "archive_work_step")


def test_the_database_refuses_a_loan_or_disposal_of_needed_material(
    signed, signer, due_rules, authorizer, histotechnologist, outside, monkeypatch
):
    bench = histotechnologist
    disposal = authorize(authorizer, signed.case)
    request = orders.place(**order(signer, signed, slide=True))
    monkeypatch.setattr(loans, "needed", lambda *args: {})
    monkeypatch.setattr("further_work.status.needed", lambda *args: {})
    for identifier in (signed.block_id, signed.slide_id):
        database_refuses(
            lambda identifier=identifier: lend(bench, signed.case, identifier),
            "archive_release_loan",
        )
    database_refuses(lambda: record(bench, disposal), "archive_release_disposal")
    monkeypatch.setattr(sendouts, "_busy", lambda *args: set())
    database_refuses(
        lambda: dispatch.send(**sending(bench, signed.case, outside, signed.block)),
        "archive_work_dispatch",
    )
    # Completed: a loan is free to go, a disposal waits for the addendum.
    act(bench, request, "produce")
    database_refuses(lambda: record(bench, disposal), "archive_release_disposal")
    lend(bench, signed.case, signed.block_id)
    monkeypatch.setattr("archive.selectors.away", lambda *args: {})
    database_refuses(lambda: record(bench, disposal), "archive_release_disposal")


def test_the_database_refuses_a_loan_of_material_that_is_out_or_disposed_of(
    signed, due_rules, authorizer, histotechnologist, outside, inside
):
    bench = histotechnologist
    loan = new_loan(bench, signed.case)
    sent = dispatch.send(**sending(bench, signed.case, outside, signed.block))
    row = {"loan": loan, "block": signed.block, "sent_by": bench}
    database_refuses(lambda: LoanItem.objects.create(**row), "archive_release_loan")
    returns.scan(**scanning(bench, sent, inside))
    disposal = dispose(authorizer, bench, signed.case)
    database_refuses(lambda: LoanItem.objects.create(**row), "archive_release_loan")
    lent = LoanItem.objects.filter(block=signed.block)
    assert not lent.exists() and DisposalItem.objects.filter(disposal=disposal).count() == 2


def test_nothing_joins_a_recorded_disposal_that_is_lent(
    signed, due_rules, authorizer, histotechnologist
):
    bench = histotechnologist
    lend(bench, signed.case, signed.block_id)
    disposal = dispose(authorizer, bench, signed.case)
    assert disposal.items.get().slide_id == signed.slide.pk
    database_refuses(
        lambda: DisposalItem.objects.create(
            disposal=disposal, block=signed.block, retain_until=today()
        ),
        "archive_release_item",
    )
