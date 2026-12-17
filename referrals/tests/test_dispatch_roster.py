"""The roster and linked handling evidence survive early constraint checks."""

from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from core.audit import record_event
from core.models import AuditEvent
from custody import events
from custody.models import Action, CustodyEvent
from referrals import dispatch, returns
from referrals.models import Dispatch, DispatchLine, ReturnAttempt
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, decision, immediate, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside
from .test_dispatch_storage import _entry, _new, _sent

pytestmark = pytest.mark.django_db


def _start(case, outside, actor, count, sequence=1):
    request = _new(case, outside, item_count=count, sequence=sequence)
    initial = _entry(request, actor)
    record_event(actor=actor, action="referrals.sent", obj=initial)
    return request


def _line(request, actor, item):
    sent = _sent(actor, request.case, item, request.laboratory_revision.location_revision_id)
    assert AuditEvent.objects.filter(
        action="custody.recorded",
        object_type="custody.custodyevent",
        object_id=str(sent.pk),
        actor=actor,
    ).exists()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO referrals_dispatchline (dispatch_id, part_id, kind, item_id, sent_id) "
            "VALUES (%s, %s, %s, %s, %s)",
            [request.pk, item.part_id, sent.kind, item.pk, sent.pk],
        )


def test_the_last_check_still_requires_every_declared_line(case, material, supervisor, outside):
    with pytest.raises(IntegrityError, match="entire roster"), transaction.atomic():
        request = _start(case, outside, supervisor, 2)
        _line(request, supervisor, material.block)
        immediate()
    assert not Dispatch.objects.exists() and not CustodyEvent.objects.exists()

    request = _start(case, outside, supervisor, 2)
    _line(request, supervisor, material.block)
    _line(request, supervisor, material.direct)
    immediate()
    assert request.lines.count() == request.item_count == 2


@pytest.mark.parametrize("defer_again", [False, True])
def test_checked_roster_cannot_grow_in_the_same_transaction(
    case, material, supervisor, outside, defer_again
):
    # Keep both inserts in the very same savepoint so the second pair passes the xmin checks.
    with pytest.raises(IntegrityError, match="original roster"), transaction.atomic():
        request = _start(case, outside, supervisor, 1)
        _line(request, supervisor, material.block)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            if defer_again:
                cursor.execute("SET CONSTRAINTS ALL DEFERRED")
        _line(request, supervisor, material.direct)
    assert not Dispatch.objects.exists() and not CustodyEvent.objects.exists()
    assert not AuditEvent.objects.filter(action__in=["referrals.sent", "custody.recorded"]).exists()


@pytest.mark.parametrize("change", ["correct", "cancel", "void", "matched", "mismatch"])
def test_another_decision_closes_the_roster_even_if_a_line_is_still_missing(
    case, material, supervisor, outside, inside, change
):
    with pytest.raises(IntegrityError, match="original roster"), transaction.atomic():
        # A void itself already requires a complete roster. Check it after both deferred checks.
        request = _start(case, outside, supervisor, 1 if change == "void" else 2)
        _line(request, supervisor, material.block)
        if change == "void":
            immediate()
            dispatch.void(**decision(supervisor, request, "void"))
            immediate()
        elif change == "cancel":
            dispatch.cancel(**decision(supervisor, request, "cancel"))
        elif change == "correct":
            dispatch.correct(**correction(supervisor, request, carrier="Revised example"))
        else:
            scan = scanning(supervisor, request, inside)
            if change == "mismatch":
                scan["identifier"] = "Different"
            assert returns.scan(**scan).outcome == change
        _line(request, supervisor, material.direct)
    assert not Dispatch.objects.exists() and not CustodyEvent.objects.exists()


def test_a_batch_checks_the_count_on_each_parent_and_rolls_back_all_of_it(
    case, material, supervisor, outside
):
    with pytest.raises(IntegrityError, match="original roster"), transaction.atomic():
        first = _start(case, outside, supervisor, 2)
        second = _start(case, outside, supervisor, 1, sequence=2)
        lines = []
        # The combined total is correct, but the second request has too many lines.
        for request, item in (
            (first, material.direct),
            (second, material.block),
            (second, material.slide),
        ):
            sent = _sent(supervisor, case, item, outside.location_revision_id)
            lines.append(
                DispatchLine(
                    dispatch=request, part=material.part, sent=sent, kind=sent.kind, item_id=item.pk
                )
            )
        DispatchLine.objects.bulk_create(lines)
    assert not Dispatch.objects.exists() and not CustodyEvent.objects.exists()


def test_multiple_lines_are_checked_together(case, material, supervisor, outside):
    fields = sending(supervisor, case, outside, material.block, material.direct, material.slide)
    with CaptureQueriesContext(connection) as queries:
        request = dispatch.send(**fields)
    inserts = [q for q in queries if 'INSERT INTO "referrals_dispatchline"' in q["sql"]]
    assert len(inserts) == 1
    assert request.lines.count() == request.item_count == 3
    immediate()
    assert dispatch.send(**fields) == request
    assert CustodyEvent.objects.count() == 3


@pytest.mark.parametrize("action", [Action.SENT, Action.RETURNED, Action.CORRECTED])
@pytest.mark.parametrize("fault", ["missing", "actor"])
def test_each_linked_handover_requires_its_own_custody_audit(
    case, material, supervisor, assistant, outside, inside, monkeypatch, action, fault
):
    fields = sending(supervisor, case, outside, material.block, material.direct)
    if action != Action.SENT:
        request = dispatch.send(**fields)
        immediate()

    def incomplete(**audit):
        # Leave the first sent or restored item and the separate referral audit intact.
        event = audit["obj"]
        if event.kind == "block" and event.item_id == material.block.pk:
            assert event.action == action
            if fault == "missing":
                return
            audit["actor"] = assistant
        record_event(**audit)

    monkeypatch.setattr(events, "record_event", incomplete)
    with pytest.raises(IntegrityError, match="custody audit"), transaction.atomic():
        if action == Action.SENT:
            dispatch.send(**fields)
        elif action == Action.RETURNED:
            returns.scan(**scanning(supervisor, request, inside, position=1))
        else:
            dispatch.void(**decision(supervisor, request, "void"))
        immediate()
    assert not ReturnAttempt.objects.exists()
    assert not AuditEvent.objects.filter(
        action__in=["referrals.matched", "referrals.voided"]
    ).exists()
    if action == Action.SENT:
        assert not Dispatch.objects.exists() and not CustodyEvent.objects.exists()
        assert not AuditEvent.objects.filter(action="referrals.sent").exists()
    else:
        assert request.revisions.count() == 1 and CustodyEvent.objects.count() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("fault", ["earlier", "object_type", "object_id", "action"])
def test_a_prechecked_manual_send_cannot_borrow_an_audit_when_it_becomes_linked(
    case, material, supervisor, outside, fault
):
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(pg_get_serial_sequence('custody_custodyevent', 'id'))")
        event_id = cursor.fetchone()[0]
    audit = dict(
        actor=supervisor,
        action=events.RECORDED,
        object_type="custody.custodyevent",
        object_id=str(event_id),
    )
    if fault == "earlier":
        # An otherwise exact attribution already committed by another transaction.
        AuditEvent.objects.create(**audit)
    with pytest.raises(IntegrityError, match="custody audit"), transaction.atomic():
        when = events.position(case.pk, "block", material.block.pk).occurred_at
        sent = CustodyEvent.objects.create(
            pk=event_id,
            case_id=case.pk,
            kind="block",
            item_id=material.block.pk,
            action=Action.SENT,
            destination_id=outside.location_revision_id,
            actor=supervisor,
            handler=supervisor,
            relinquished_by=supervisor,
            occurred_at=when,
            handled_at=when,
            submission_id=uuid4(),
        )
        if fault != "earlier":
            AuditEvent.objects.create(**(audit | {fault: "other"}))
        immediate()
        request = _start(case, outside, supervisor, 1)
        linked = DispatchLine.objects.create(
            dispatch=request, part=material.part, sent=sent, kind=sent.kind, item_id=sent.item_id
        )
    # The unlinked transfer passed its early check. The linked pair failed on commit.
    assert linked.sent_id == event_id
    assert not CustodyEvent.objects.exists() and not Dispatch.objects.exists()
