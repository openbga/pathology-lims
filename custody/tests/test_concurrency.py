"""Transactions in separate PostgreSQL sessions. Observe each wait before committing."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from accounts.acting import close_access
from cases.tests import issued
from custody.models import CustodyEvent, Location
from custody.selectors import history
from custody.services import create_location, handover
from custody.tests.helpers import edit, location, move, moves, scope
from labels.tests.test_concurrency import waiting
from stations import services
from stations.models import Scan
from stations.services import verify
from stations.tests.helpers import scan_args, target

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("second", ["same", "changed", "competing", "rollback"])
def test_first_placement_serializes_retries_and_competing_moves(
    case, material, supervisor, assistant, second
):
    desk = location(supervisor)
    store = location(supervisor, "STORE", "storage")
    first = moves(supervisor, case, material.block, desk)
    competing = moves(assistant, case, material.block, store)
    if second == "same":
        competing = first
    elif second == "changed":
        competing = first | dict(destination_id=store.pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            placed = handover(**first)
            pending = waiting(pool, handover, **competing)
            if second == "rollback":
                transaction.set_rollback(True)
        if second in ("changed", "competing"):
            with pytest.raises(ValidationError):
                pending.result(timeout=20)
        elif second == "same":
            assert pending.result(timeout=20) == placed
        else:
            assert pending.result(timeout=20).destination.location == store
    only = CustodyEvent.objects.get()
    assert only.previous is None and only.actor == (
        assistant if second == "rollback" else supervisor
    )


@pytest.mark.parametrize("change", ["actor", "receiver", "closure", "retirement", "rejection"])
def test_access_and_eligibility_after_wait(
    case, material, supervisor, assistant, histotechnologist, change
):
    from histology.checking import reject_slide

    desk = location(supervisor)
    submitted = moves(assistant, case, material.slide, desk, histotechnologist)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change in ("actor", "receiver"):
                person = assistant if change == "actor" else histotechnologist
                close_access([person.pk])
                person.groups.clear()
            elif change == "closure":
                issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate.")
            elif change == "retirement":
                edit(supervisor, desk, is_active=False)
            else:
                reject_slide(
                    actor=supervisor,
                    case_id=case.pk,
                    slide_id=material.slide.pk,
                    expected_revision=material.slide.revision,
                    reason="Rejected.",
                    to_cut_again=False,
                )
            pending = waiting(pool, handover, **submitted)
        with pytest.raises(PermissionDenied if change == "actor" else ValidationError):
            pending.result(timeout=20)
    assert not CustodyEvent.objects.exists()


@pytest.mark.parametrize("station_first", [True, False])
def test_station_placement_and_handover_cannot_both_replace_the_same_head(
    case, material, supervisor, histotechnologist, station_first
):
    bench = location(supervisor)
    store = location(supervisor, "SHELF", "storage")
    args = scan_args(
        histotechnologist, target(case, "embedding", material.block), f"{case.number}-A1"
    ) | dict(location_id=bench.pk)
    manual = moves(supervisor, case, material.block, store)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if station_first:
                assert verify(**args).outcome == "matched"
                pending = waiting(pool, handover, **manual)
            else:
                handover(**manual)
                pending = waiting(pool, verify, **args)
        if station_first:
            with pytest.raises(ValidationError, match="changed"):
                pending.result(timeout=20)
        else:
            assert pending.result(timeout=20).outcome == "stale"
    latest = CustodyEvent.objects.exclude(action="observed").get()
    assert latest.destination.location == (bench if station_first else store)
    if not station_first:
        observed = CustodyEvent.objects.get(action="observed")
        assert (
            observed.previous == latest
            and observed.destination == observed.source == latest.destination
        )


@pytest.mark.parametrize("edit_first", [True, False])
def test_a_catalog_edit_cannot_silently_turn_a_verification_into_an_external_transfer(
    case, material, supervisor, histotechnologist, edit_first
):
    bench = location(supervisor)
    args = scan_args(
        histotechnologist, target(case, "embedding", material.block), f"{case.number}-A1"
    ) | dict(location_id=bench.pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if edit_first:
                edit(supervisor, bench, kind="external")
                pending = waiting(pool, verify, **args)
            else:
                assert verify(**args).outcome == "matched"
                pending = waiting(pool, edit, supervisor, bench, kind="external")
        if edit_first:
            assert pending.result(timeout=20).outcome == "stale"
            assert not CustodyEvent.objects.get().destination_id
        else:
            with pytest.raises(ValidationError, match="custody history"):
                pending.result(timeout=20)
            assert CustodyEvent.objects.get().destination.kind == "bench"


def test_two_cases_can_observe_each_others_last_commit_without_cross_locking(
    case, another_case, supervisor, assistant, monkeypatch
):
    first, second = case.parts.first(), another_case.parts.get()
    bench = location(supervisor)
    office = location(supervisor, "OFFICE", "office")
    mine = move(supervisor, case, first, bench)
    theirs = move(assistant, another_case, second, office)
    left = scan_args(supervisor, target(case, "grossing", first), second.label) | dict(
        location_id=bench.pk
    )
    right = scan_args(assistant, target(another_case, "grossing", second), first.label) | dict(
        location_id=office.pk
    )
    sync = Barrier(2)
    lock = services.lock_case_parts

    def meet(**kwargs):
        result = lock(**kwargs)
        sync.wait(timeout=10)
        return result

    def post(args):
        try:
            return verify(**args)
        finally:
            connections.close_all()

    monkeypatch.setattr(services, "lock_case_parts", meet)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(post, args) for args in (left, right)]
        assert all(result.result(timeout=20).outcome == "mismatch" for result in pending)
    assert Scan.objects.count() == 2
    for prev, actor in [(mine, assistant), (theirs, supervisor)]:
        observation = CustodyEvent.objects.get(previous=prev)
        assert observation.actor == actor and observation.destination == prev.destination
        assert not observation.handler_id


def test_an_observation_keeps_the_sampled_location_if_a_move_commits_before_insert(
    case, material, supervisor, billing, monkeypatch
):
    from custody import events
    from stations.selectors import lookup_token

    first = location(supervisor)
    second = location(supervisor, "SECOND")
    prior = move(supervisor, case, material.part, first)
    sync = Barrier(2)
    sample = events.position

    def observed(*args):
        result = sample(*args)
        sync.wait(timeout=10)
        sync.wait(timeout=10)
        return result

    def submit():
        try:
            return services.lookup(
                actor=billing, token=lookup_token(billing), identifier=material.part.label
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with monkeypatch.context() as patch:
            patch.setattr(events, "position", observed)
            pending = pool.submit(submit)
            sync.wait(timeout=10)
        moved = move(supervisor, case, material.part, second)
        sync.wait(timeout=10)
        assert pending.result(timeout=20).outcome == "found"
    observation = CustodyEvent.objects.get(action="observed")
    assert observation.previous == prior and observation.destination == prior.destination
    assert observation.occurred_at <= moved.occurred_at <= observation.recorded_at
    page = history(billing, **scope(case, material.part))
    assert [e.pk for e in page.events] == [prior.pk, observation.pk, moved.pk]
    assert page.row.location == second and page.row.handler == supervisor.username


def test_all_services_refuse_a_snapshot_write(case, material, supervisor):
    bench = location(supervisor)
    post = moves(supervisor, case, material.part, bench)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            handover(**post)
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            edit(supervisor, bench, is_active=False)
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            create_location(actor=supervisor, code="OTHER", name="Office", kind="office")
    assert not CustodyEvent.objects.exists() and Location.objects.get().is_active


@pytest.mark.parametrize("collision", ["code", "name"])
def test_duplicate_location_race_fails_as_an_input_error(supervisor, collision):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first = location(supervisor)
            pending = waiting(
                pool,
                create_location,
                actor=supervisor,
                code=first.code if collision == "code" else "SECOND",
                name=first.name.upper() if collision == "name" else "Another location",
                kind="office",
            )
        with pytest.raises(ValidationError) as error:
            pending.result(timeout=20)
    assert collision in error.value.message_dict
    assert Location.objects.get() == first


@pytest.mark.parametrize("rollback", [True, False])
def test_catalog_writers_serialize_before_allocating_revision_keys(
    case, material, supervisor, rollback
):
    bench = location(supervisor)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            earlier = location(supervisor, "EARLIER")
            boundary = earlier.revisions.get().pk
            pending = waiting(pool, location, supervisor, "LATER")
            with connection.cursor() as cursor:
                # A trigger on the revision itself would be too late: its identity
                # would already have been allocated in the blocked transaction.
                cursor.execute(
                    "SELECT pg_sequence_last_value("
                    "pg_get_serial_sequence('custody_locationrevision', 'id')::regclass)"
                )
                assert cursor.fetchone()[0] == boundary
            args = scan_args(
                supervisor, target(case, "embedding", material.block), f"{case.number}-A1"
            )
            if rollback:
                transaction.set_rollback(True)
        later = pending.result(timeout=20)
    assert later.revisions.get().pk > boundary
    with pytest.raises(ValidationError, match="Review the location"):
        verify(**args, location_id=later.pk)
    assert not Scan.objects.exists()
    assert verify(**args, location_id=bench.pk).verified_at.code == bench.code
    assert CustodyEvent.objects.get().destination.location == bench


def test_handler_correction_rechecks_the_retired_place_after_wait(
    case, material, supervisor, assistant
):
    bench = location(supervisor)
    previous = move(supervisor, case, material.slide, bench)
    retired = edit(supervisor, bench, is_active=False)
    post = moves(
        supervisor,
        case,
        material.slide,
        retired,
        assistant,
        correction=True,
        reason="Wrong handler.",
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            edit(supervisor, retired, name="Renamed retired bench")
            pending = waiting(pool, handover, **post)
        with pytest.raises(ValidationError, match="changed"):
            pending.result(timeout=20)
    assert CustodyEvent.objects.get() == previous
