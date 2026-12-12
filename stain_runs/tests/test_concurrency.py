"""Concurrent bench submissions in real, independently committed PostgreSQL sessions."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from accounts.acting import close_access
from cases.tests import issued
from core.models import AuditEvent
from custody.models import CustodyEvent
from histology.checking import record_checked, reject_slide
from histology.models import Slide
from labels.tests.test_concurrency import waiting
from stain_runs import selectors, services
from stain_runs.models import Attempt, Member, Result, Run
from stain_runs.tests.helpers import (
    abandon_args,
    close,
    end_args,
    scan,
    scan_args,
    start,
    start_args,
)
from stations.models import Scan

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("other", ["same submission", "second reader", "another run", "rollback"])
def test_a_slide_is_counted_once_and_competing_rosters_cannot_overlap(
    roster, supervisor, histotechnologist, other
):
    slide = roster[0]
    pk = start(supervisor, slide)
    first = scan_args(supervisor, pk, slide)
    other_pk = start(supervisor, slide) if other == "another run" else pk
    second = first if other == "same submission" else scan_args(histotechnologist, other_pk, slide)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            accepted = services.scan(**first)
            pending = waiting(pool, services.scan, **second)
            if other == "rollback":
                transaction.set_rollback(True)
        result = pending.result(timeout=20)
    if other == "same submission":
        assert result == accepted
    stale = other in ("second reader", "another run")
    assert result.outcome == ("stale" if stale else "matched")
    assert Member.objects.get().attempt.scan.actor == (
        histotechnologist if other == "rollback" else supervisor
    )
    assert Attempt.objects.count() == Scan.objects.count() == (2 if stale else 1)
    assert AuditEvent.objects.filter(action=services.COUNTED).count() == 1
    assert CustodyEvent.objects.filter(action="verified").count() == 1
    if other == "another run":
        assert not selectors.workspace(supervisor, run_id=other_pk).rows[0].token
        close(supervisor, pk, "missing")
        assert scan(histotechnologist, other_pk, slide).outcome == "matched"
        assert Member.objects.count() == 2


@pytest.mark.parametrize("closing_first", [True, False])
def test_scan_versus_end_uses_the_entire_cross_case_roster(
    roster, supervisor, histotechnologist, closing_first
):
    slide, _, other = roster
    pk = start(supervisor, slide, other)
    scan(supervisor, pk, slide)
    finish = (services.end, end_args(supervisor, pk, reaction="missing"))
    check = (services.scan, scan_args(histotechnologist, pk, other))
    (first, fields), (second, competing) = (finish, check) if closing_first else (check, finish)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first(**fields)
            pending = waiting(pool, second, **competing)
        with pytest.raises(ValidationError, match="ended" if closing_first else "changed"):
            pending.result(timeout=20)
    assert Result.objects.exists() == closing_first
    assert Member.objects.count() == (1 if closing_first else 2)
    assert not Slide.objects.get(pk=other.pk).stained_at
    if not closing_first:
        close(supervisor, pk, "missing")
        assert Slide.objects.filter(stained_at__isnull=False).count() == 2


@pytest.mark.parametrize("change", ["rejection", "closure", "role"])
@pytest.mark.parametrize("action", ["scan", "end"])
def test_another_counted_case_or_a_role_changes_while_this_request_waits(
    action, change, roster, supervisor, histotechnologist, another_case
):
    slide, _, other = roster
    pk = start(supervisor, slide, other)
    scan(supervisor, pk, other)
    if action == "scan":
        call, args = services.scan, scan_args(histotechnologist, pk, slide)
    else:
        call, args = services.end, end_args(histotechnologist, pk, reaction="missing")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "role":
                close_access([histotechnologist.pk])
                histotechnologist.groups.clear()
            elif change == "closure":
                issued.cancel_case(actor=supervisor, case_id=another_case.pk, reason="Duplicate.")
            else:
                reject_slide(
                    actor=supervisor,
                    case_id=another_case.pk,
                    slide_id=other.pk,
                    expected_revision=other.revision,
                    reason="Example.",
                    to_cut_again=False,
                )
            pending = waiting(pool, call, **args)
        if change == "role":
            with pytest.raises(PermissionDenied):
                pending.result(timeout=20)
        elif action == "end":
            with pytest.raises(ValidationError, match="changed"):
                pending.result(timeout=20)
        else:
            assert pending.result(timeout=20).outcome == "stale"
    assert Member.objects.count() == 1 and not Result.objects.exists()
    assert not Slide.objects.filter(stained_at__isnull=False).exists()
    if change != "role":
        services.abandon(**abandon_args(supervisor, pk))
        assert not selectors.case_controls(supervisor, another_case.pk)[other.pk].latest


@pytest.mark.parametrize("reaction", ["acceptable", "unacceptable", "missing"])
def test_waiting_check_sees_only_the_committed_result(
    roster, supervisor, histotechnologist, another_case, reaction
):
    slide = roster[-1]
    pk = start(supervisor, slide)
    scan(supervisor, pk, slide)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            close(supervisor, pk, reaction)
            pending = waiting(
                pool,
                record_checked,
                actor=histotechnologist,
                case_id=another_case.pk,
                slides=[slide],
                by_scan=True,
            )
        if reaction == "acceptable":
            assert pending.result(timeout=20)[0].pk == slide.pk
        else:
            with pytest.raises(ValidationError):
                pending.result(timeout=20)
    slide.refresh_from_db()
    assert bool(slide.checked_at) == (reaction == "acceptable")
    assert CustodyEvent.objects.filter(action="checked").exists() == (reaction == "acceptable")


@pytest.mark.parametrize("checking_first", [True, False])
def test_new_membership_and_check_of_a_previous_acceptance_serialize(
    roster, supervisor, histotechnologist, case, checking_first
):
    slide = roster[0]
    pk = start(supervisor, slide)
    scan(supervisor, pk, slide)
    close(supervisor, pk)
    later = start(supervisor, slide)
    check = (record_checked, dict(actor=histotechnologist, case_id=case.pk, slides=[slide]))
    observe = (services.scan, scan_args(supervisor, later, slide))
    (first, args), (second, other) = (check, observe) if checking_first else (observe, check)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first(**args)
            pending = waiting(pool, second, **other)
        if checking_first:
            assert pending.result(timeout=20).outcome == "stale"
        else:
            with pytest.raises(ValidationError, match="still open"):
                pending.result(timeout=20)
    assert bool(Slide.objects.get(pk=slide.pk).checked_at) == checking_first
    assert Member.objects.count() == (1 if checking_first else 2)


def test_opposite_selections_lock_in_the_same_order(
    roster, case, another_case, supervisor, histotechnologist, monkeypatch
):
    starts = [start_args(supervisor, *roster), start_args(histotechnologist, *reversed(roster))]
    previous = services.lock_case_parts
    together = Barrier(2)
    order = {supervisor.pk: [], histotechnologist.pk: []}

    def locked(**kwargs):
        sequence = order[kwargs["actor"].pk]
        if not sequence:
            together.wait(timeout=10)
        sequence.append(kwargs["case_id"])
        return previous(**kwargs)

    def submit(fields):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '20s'")
            return services.start(**fields)
        finally:
            connections.close_all()

    monkeypatch.setattr(services, "lock_case_parts", locked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(submit, args) for args in starts]
        assert len({pending.result(timeout=30) for pending in results}) == 2
    assert list(order.values()) == [sorted([case.pk, another_case.pk])] * 2
    assert Run.objects.count() == 2 and not Member.objects.exists()


def test_all_writes_require_read_committed(roster, supervisor):
    fields = start_args(supervisor, roster[0])
    pk = services.start(**fields)
    actions = [
        (services.start, fields),
        (services.scan, scan_args(supervisor, pk, roster[0])),
        (services.end, end_args(supervisor, pk)),
        (services.abandon, abandon_args(supervisor, pk)),
    ]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        for call, kwargs in actions:
            with pytest.raises(ValidationError, match="READ COMMITTED"):
                call(**kwargs)
