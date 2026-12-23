"""Entering, matching, correcting and resolving paper receipts, and closing their list."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction

from cases.tests.test_correction_services import cancel
from core.models import AuditEvent
from outages import services
from outages.models import ChangeKind, Outage, Outcome, PaperReceipt, PaperReceiptChange
from outages.selectors import (
    CONFLICT,
    conflicts_of,
    outages_of,
    overlapping,
    with_conflicts,
)

pytestmark = pytest.mark.django_db
REASON = "Read the paper log again."


def conflicting():
    return set(
        with_conflicts(PaperReceipt.objects.all()).filter(CONFLICT).values_list("number", flat=True)
    )


def kinds(receipt):
    return list(receipt.changes.order_by("sequence").values_list("kind", flat=True))


def shared(*others):
    """The evidence of a conflict with `others`, as the confirm form carries it."""
    return [f"shared-{other.pk}" for other in others]


def leaves(user):
    """The person no longer works at the laboratory."""
    user.groups.clear()
    user.is_active = False
    user.save(update_fields=["is_active"])


def refused(match, call, *args, **kwargs):
    with pytest.raises(ValidationError) as caught:
        call(*args, **kwargs)
    assert match in " ".join(caught.value.messages)


def test_a_receipt_records_who_received_it_and_who_entered_it(
    enter, accessioner, histotechnologist, start
):
    receipt = enter(" T-001 ")
    assert (receipt.number, receipt.received_by, receipt.entered_by) == (
        "T-001",
        histotechnologist,
        accessioner,
    )
    assert receipt.received_at == start + timedelta(hours=1) < receipt.entered_at
    assert receipt.outcome == Outcome.UNMATCHED
    event = AuditEvent.objects.get(action="paper_receipt.entered")
    assert event.actor == accessioner and event.after["received_by"] == histotechnologist.pk


def test_a_repeated_number_shows_the_existing_match_and_saves_nothing(enter, case, other_case):
    first = enter("t-7", case_number=case.number)
    changes, events = PaperReceiptChange.objects.count(), AuditEvent.objects.count()
    with pytest.raises(services.Repeated) as caught:
        enter("T-7", case_number=other_case.number)
    assert caught.value.receipt == first and caught.value.receipt.case_id == case.pk
    assert PaperReceipt.objects.count() == 1
    assert (PaperReceiptChange.objects.count(), AuditEvent.objects.count()) == (changes, events)


def test_another_outage_may_use_the_same_number(enter, accessioner, start):
    enter("T-1")
    later = services.open_outage(
        actor=accessioner, started_at=start, ended_at=start + timedelta(hours=2)
    )
    assert enter("T-1", outage_id=later.pk).outage == later


def test_what_an_entry_must_say(enter, start, clinic, make_user, case, supervisor):
    refused("at least one digit", enter, "Zzfamily Qqgiven")
    refused("within the paper log's period", enter, received_at=start - timedelta(minutes=1))
    refused("within the paper log's period", enter, received_at=start + timedelta(hours=4))
    refused("laboratory account", enter, received_by=make_user("portal", client=clinic).pk)
    refused("No case found", enter, case_number="S99-000001")
    cancel(supervisor, case)
    refused("is cancelled", enter, case_number=case.number)
    assert not PaperReceipt.objects.exists()


def test_a_corrected_match_needs_a_reason_and_keeps_the_earlier_one(
    enter, act, accessioner, case, other_case
):
    receipt = enter()
    act(services.match_receipt, accessioner, receipt, case_number=case.number.lower())
    refused(
        "reason",
        act,
        services.match_receipt,
        accessioner,
        receipt,
        case_number=other_case.number,
    )
    act(
        services.match_receipt,
        accessioner,
        receipt,
        case_number=other_case.number,
        reason=REASON,
    )
    act(services.match_receipt, accessioner, receipt, case_number="", reason=REASON)
    receipt.refresh_from_db()
    assert receipt.outcome == Outcome.UNMATCHED and receipt.case is None
    assert list(receipt.changes.values_list("kind", "case", "reason")) == [
        ("entered", None, ""),
        ("matched", case.pk, ""),
        ("matched", other_case.pk, REASON),
        ("unmatched", None, REASON),
    ]
    event = AuditEvent.objects.get(action="paper_receipt.unmatched")
    assert (event.before["case"], event.after["case"], event.reason) == (
        other_case.pk,
        None,
        REASON,
    )


def test_details_are_corrected_with_a_reason(enter, act, accessioner, supervisor, start):
    receipt = enter("T-1")
    enter("T-2")
    same = {
        "number": "T-1",
        "received_by": receipt.received_by_id,
        "received_at": receipt.received_at,
    }

    def correct(**changes):
        return act(
            services.correct_receipt, accessioner, receipt, **{**same, "reason": REASON, **changes}
        )

    refused("Nothing changed", correct)
    refused("Another receipt", correct, number="t-2")
    refused("reason", correct, number="T-3", reason=" ")
    correct(number="T-3", received_by=supervisor.pk)
    first, second = receipt.changes.order_by("sequence")
    assert (first.number, second.number, second.received_by) == ("T-1", "T-3", supervisor)


def test_two_receipts_of_one_case_conflict_until_each_is_confirmed_or_corrected(
    enter, act, supervisor, accessioner, case, other_case
):
    first, second = (enter(number, case_number=case.number) for number in ("T-1", "T-2"))
    assert conflicting() == {"T-1", "T-2"}
    with pytest.raises(PermissionDenied):
        act(services.confirm_match, accessioner, first, conflicts=shared(second), reason=REASON)
    act(services.confirm_match, supervisor, first, conflicts=shared(second), reason=REASON)
    assert conflicting() == {"T-2"}
    act(
        services.match_receipt,
        accessioner,
        second,
        case_number=other_case.number,
        reason=REASON,
    )
    assert conflicting() == set()
    # A new match is confirmed on its own account.
    act(services.match_receipt, accessioner, first, case_number=other_case.number, reason=REASON)
    assert conflicting() == {"T-1", "T-2"}


def test_a_case_cancelled_later_conflicts_and_is_never_confirmed_unseen(
    enter, act, supervisor, case
):
    first = enter("T-1", case_number=case.number)
    second = enter("T-2", case_number=case.number)
    cancel(supervisor, case)
    row = with_conflicts(PaperReceipt.objects.filter(pk=first.pk)).get()
    assert conflicts_of(row) == ["shared", "cancelled"]
    confirm = {"reason": REASON}
    refused(
        "changed",
        act,
        services.confirm_match,
        supervisor,
        first,
        conflicts=shared(second),
        **confirm,
    )
    act(
        services.confirm_match,
        supervisor,
        first,
        conflicts=["cancelled", *shared(second)],
        **confirm,
    )
    assert conflicting() == {"T-2"}
    refused("no conflict", act, services.confirm_match, supervisor, first, conflicts=[], **confirm)


def test_a_list_closes_only_when_resolved_and_equal_to_the_paper(
    enter, act, outage, supervisor, accessioner, case
):
    close = services.close_outage
    matched, open_one, mistake = enter("T-1", case_number=case.number), enter("T-2"), enter("T-9")
    refused("2 left", act, close, supervisor, outage, paper_total=3)
    act(services.record_without_case, supervisor, open_one, on_log=True, reason=REASON)
    act(services.record_without_case, supervisor, mistake, on_log=False, reason=REASON)
    refused(
        "2 receipts on the paper log and you counted 3",
        act,
        close,
        supervisor,
        outage,
        paper_total=3,
    )
    with pytest.raises(PermissionDenied):
        act(close, accessioner, outage, paper_total=2)
    closed = act(close, supervisor, outage, paper_total=2)
    assert (closed.paper_total, closed.closed_by) == (2, supervisor)
    assert outages_of(supervisor).values_list("receipt_count", "unresolved").get() == (2, 0)
    refused("closed", enter, "T-3")
    refused(
        "closed", act, services.match_receipt, accessioner, matched, case_number="", reason=REASON
    )
    with pytest.raises(PermissionDenied):
        act(services.reopen_outage, accessioner, outage, reason=REASON)
    act(services.reopen_outage, supervisor, outage, reason=REASON)
    enter("T-3")
    # The closing and its total stay in the history.
    assert AuditEvent.objects.get(action="outage.closed").after["paper_total"] == 2


def test_a_conflict_keeps_a_list_open(enter, act, outage, supervisor, case):
    enter("T-1", case_number=case.number)
    enter("T-2", case_number=case.number)
    refused("2 left", act, services.close_outage, supervisor, outage, paper_total=2)


def test_the_period_is_corrected_with_a_reason_and_covers_its_receipts(
    enter, act, outage, accessioner, start
):
    enter()
    correct = {"started_at": start, "ended_at": start + timedelta(minutes=30), "reason": REASON}
    refused("outside this period", act, services.correct_outage, accessioner, outage, **correct)
    correct["ended_at"] = start + timedelta(hours=2)
    refused(
        "reason", act, services.correct_outage, accessioner, outage, **{**correct, "reason": ""}
    )
    act(services.correct_outage, accessioner, outage, **correct)
    event = AuditEvent.objects.get(action="outage.corrected")
    assert event.reason == REASON and event.before["ended_at"] != event.after["ended_at"]
    for ended in (start, start + timedelta(days=9)):
        with pytest.raises(ValidationError):
            services.open_outage(actor=accessioner, started_at=start, ended_at=ended)


def test_a_stale_form_changes_nothing(enter, accessioner, case):
    receipt = enter()
    services.match_receipt(
        actor=accessioner, receipt_id=receipt.pk, expected_revision=1, case_number=case.number
    )
    refused(
        "changed",
        services.match_receipt,
        actor=accessioner,
        receipt_id=receipt.pk,
        expected_revision=1,
        case_number="",
        reason=REASON,
    )
    assert kinds(receipt) == ["entered", "matched"]


@pytest.mark.parametrize("role", ["histotechnologist", "pathologist", "billing"])
def test_other_roles_change_nothing(request, role, enter, act, outage, start):
    user = request.getfixturevalue(role)
    receipt = enter()
    for call in (
        lambda: enter("T-5", actor=user),
        lambda: act(services.match_receipt, user, receipt, case_number=""),
        lambda: act(services.close_outage, user, outage, paper_total=1),
        lambda: services.open_outage(
            actor=user, started_at=start, ended_at=start + timedelta(hours=1)
        ),
    ):
        with pytest.raises(PermissionDenied):
            call()


@pytest.mark.django_db(transaction=True)
def test_one_number_entered_twice_at_once_is_one_receipt(enter):
    ready = Barrier(2)

    def send(_):
        try:
            ready.wait(10)
            return enter("T-1")
        except services.Repeated as exc:
            return exc
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, range(2)))
    [repeat] = [item for item in results if isinstance(item, services.Repeated)]
    assert repeat.receipt == PaperReceipt.objects.get()


def test_the_database_keeps_receipts_changes_and_closed_lists(enter, act, outage, supervisor, case):
    receipt = enter("T-1", case_number=case.number)
    change = receipt.changes.first()
    unmatched = enter("T-2")
    everything = {"closed_at": receipt.entered_at, "closed_by": supervisor}

    def refuse(call):
        with pytest.raises(DatabaseError), transaction.atomic():
            call()

    refuse(lambda: PaperReceiptChange.objects.filter(pk=change.pk).update(reason="Other"))
    refuse(lambda: PaperReceiptChange.objects.filter(pk=change.pk).delete())
    refuse(lambda: PaperReceipt.objects.filter(pk=receipt.pk).update(entered_by=supervisor))
    refuse(lambda: Outage.objects.filter(pk=outage.pk).update(paper_total=2, **everything))
    act(services.record_without_case, supervisor, unmatched, on_log=True, reason=REASON)
    refuse(lambda: Outage.objects.filter(pk=outage.pk).update(paper_total=1, **everything))
    act(services.close_outage, supervisor, outage, paper_total=2)
    refuse(lambda: PaperReceipt.objects.filter(pk=receipt.pk).update(number="T-5"))
    refuse(lambda: Outage.objects.filter(pk=outage.pk).update(started_at=receipt.entered_at))
    refuse(lambda: Outage.objects.filter(pk=outage.pk).delete())
    assert set(ChangeKind.values) >= set(kinds(receipt))


def test_a_receipt_that_joins_a_conflict_meanwhile_is_not_confirmed_unseen(
    enter, act, supervisor, case
):
    first, second = (enter(number, case_number=case.number) for number in ("T-1", "T-2"))
    seen = shared(second)
    third = enter("T-3", case_number=case.number)
    confirm = {"reason": REASON}
    refused("changed", act, services.confirm_match, supervisor, first, conflicts=seen, **confirm)
    act(services.confirm_match, supervisor, first, conflicts=shared(second, third), **confirm)
    assert conflicting() == {"T-2", "T-3"}


def test_a_receiver_who_left_stays_on_the_receipt_and_is_no_new_choice(
    enter, act, accessioner, supervisor, histotechnologist, start
):
    receipt, other = enter("T-1"), enter("T-2", received_by=supervisor.pk)
    leaves(histotechnologist)
    details = {
        "received_by": histotechnologist.pk,
        "received_at": receipt.received_at,
        "reason": REASON,
    }
    corrected = act(services.correct_receipt, accessioner, receipt, number="T-10", **details)
    assert (corrected.number, corrected.received_by) == ("T-10", histotechnologist)
    refused(
        "with a role", act, services.correct_receipt, accessioner, other, number="T-2", **details
    )
    refused("with a role", enter, "T-3")


def test_a_receipt_counts_again_only_within_the_period(
    enter, act, accessioner, supervisor, outage, start, case
):
    receipt = enter(received_at=start + timedelta(hours=2))
    resolve = {"reason": REASON}
    act(services.record_without_case, supervisor, receipt, on_log=False, **resolve)
    act(
        services.correct_outage,
        accessioner,
        outage,
        started_at=start,
        ended_at=start + timedelta(hours=1),
        **resolve,
    )
    for call, actor, values in (
        (services.match_receipt, accessioner, {"case_number": case.number}),
        (services.match_receipt, accessioner, {"case_number": ""}),
        (services.record_without_case, supervisor, {"on_log": True}),
    ):
        refused("outside the paper log", act, call, actor, receipt, **values, **resolve)
    receipt.refresh_from_db()
    assert receipt.outcome == Outcome.NOT_ON_LOG


@pytest.mark.parametrize(
    ("first", "again"),
    [
        ("\u00c9-1", "e\u0301-1"),
        ("T-1", "t-1\u200b"),
        ("T-1", "\uff34-\uff11"),
        ("T-1", "T\u20111"),
        ("\u00c9-1", "e\u200b\u0301-1"),
    ],
)
def test_one_number_typed_another_way_is_the_same_number(enter, first, again):
    receipt = enter(first)
    with pytest.raises(services.Repeated) as caught:
        enter(again)
    assert caught.value.receipt == receipt


def test_lists_of_the_same_time_are_named(outage, accessioner, start):
    def opened(begins, ends):
        return services.open_outage(
            actor=accessioner,
            started_at=start + timedelta(hours=begins),
            ended_at=start + timedelta(hours=ends),
        )

    same = opened(2, 4)
    opened(3, 5)
    opened(-2, 0)
    assert overlapping(outage) == [same]


@pytest.mark.django_db(transaction=True)
def test_a_list_closed_while_a_receipt_is_entered_never_misses_it(enter, act, outage, supervisor):
    ready = Barrier(2)

    def attempt(call):
        try:
            ready.wait(10)
            return call()
        except ValidationError as exc:
            return exc
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        entering = pool.submit(attempt, lambda: enter("T-1"))
        closing = pool.submit(
            attempt, lambda: act(services.close_outage, supervisor, outage, paper_total=0)
        )
    results = [entering.result(), closing.result()]
    assert sum(isinstance(item, ValidationError) for item in results) == 1
    outage.refresh_from_db()
    assert (outage.closed_at is None) == PaperReceipt.objects.exists()
