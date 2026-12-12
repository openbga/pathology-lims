"""Two PostgreSQL sessions, with lock waits observed before the first one commits."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, connections, transaction

from accounts.acting import close_access
from cases.tests import issued
from cases.tests.test_corrections import details_of
from core.models import AuditEvent
from histology.checking import reject_slide
from labels.tests.test_concurrency import waiting
from stations import services
from stations.models import Inventory, Scan
from stations.selectors import lookup_token, workspace
from stations.services import SCANNED, lookup, start_inventory, verify
from stations.tests.helpers import scan_args, start, target

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("second", ["same", "other", "rollback"])
def test_simultaneous_attempts_count_once(case, material, supervisor, histotechnologist, second):
    scope = target(case, "assembly")
    start(supervisor, case)
    first = scan_args(supervisor, scope, f"{case.number}-A-1")
    competing = (
        first if second == "same" else scan_args(histotechnologist, scope, first["identifier"])
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            assert verify(**first).outcome == "matched"
            pending = waiting(pool, verify, **competing)
            if second == "rollback":
                transaction.set_rollback(True)
        assert pending.result(timeout=20).outcome == ("already" if second == "other" else "matched")
    accepted = Scan.objects.get(outcome="matched")
    assert accepted.actor == (histotechnologist if second == "rollback" else supervisor)
    assert workspace(supervisor, **scope).assembly.scanned == 1
    assert (
        Scan.objects.count()
        == AuditEvent.objects.filter(action=SCANNED).count()
        == (2 if second == "other" else 1)
    )


def test_two_inventory_starts_do_not_erase_each_others_count(
    case, material, histotechnologist, supervisor
):
    scope = target(case, "assembly")
    token = workspace(histotechnologist, **scope).assembly.start_token
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            pk = start(supervisor, case)
            pending = waiting(
                pool,
                start_inventory,
                actor=histotechnologist,
                case_id=case.pk,
                token=token,
            )
        with pytest.raises(ValidationError, match="inventory changed"):
            pending.result(timeout=20)
    assert Inventory.objects.get().pk == pk


def test_unknown_lookup_retry_has_one_event(billing):
    args = dict(actor=billing, token=lookup_token(billing), identifier="Unreadable")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first = lookup(**args)
            pending = waiting(pool, lookup, **args)
        assert pending.result(timeout=20) == first
    assert Scan.objects.get().outcome == "unknown"
    assert AuditEvent.objects.filter(action=SCANNED).count() == 1


@pytest.mark.parametrize("change", ["receipt", "role", "closure", "rejection", "refresh"])
def test_commit_observed_after_wait(case, material, supervisor, histotechnologist, change):
    scope = target(case, "assembly")
    start(supervisor, case)
    args = scan_args(histotechnologist, scope, f"{case.number}-A-1")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "role":
                close_access([histotechnologist.pk])
                histotechnologist.groups.clear()
            elif change == "receipt":
                issued.correct_case(
                    actor=supervisor,
                    case_id=case.pk,
                    reason="Receipt corrected.",
                    **details_of(case, received_at=case.received_at + timedelta(minutes=1)),
                )
            elif change == "closure":
                issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate.")
            elif change == "refresh":
                start(supervisor, case)
            else:
                reject_slide(
                    actor=supervisor,
                    case_id=case.pk,
                    slide_id=material.slide.pk,
                    expected_revision=1,
                    reason="Synthetic rejection.",
                    to_cut_again=False,
                )
            pending = waiting(pool, verify, **args)
        if change in ("closure", "role"):
            with pytest.raises(PermissionDenied if change == "role" else ValidationError):
                pending.result(timeout=20)
            assert not Scan.objects.exists()
        else:
            assert pending.result(timeout=20).outcome == "stale"
            assert Scan.objects.get().outcome == "stale"
            assert not workspace(supervisor, **scope).assembly.scanned


def test_two_cross_case_mismatches_never_lock_the_other_case(
    case, another_case, supervisor, plain_assistant, monkeypatch
):
    one, two = case.parts.first(), another_case.parts.get()
    left = scan_args(supervisor, target(case, "grossing", one), two.label)
    right = scan_args(plain_assistant, target(another_case, "grossing", two), one.label)
    together = Barrier(2)
    lock = services.lock_case_parts

    def hold_each_case(**kwargs):
        result = lock(**kwargs)
        together.wait(timeout=10)
        return result

    def submit(args):
        try:
            return verify(**args)
        finally:
            connections.close_all()

    monkeypatch.setattr(services, "lock_case_parts", hold_each_case)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, args) for args in (left, right)]
        assert all(f.result(timeout=20).outcome == "mismatch" for f in futures)
    assert Scan.objects.count() == 2


def test_all_writes_require_read_committed(case, material, supervisor):
    form = scan_args(supervisor, target(case, "grossing", material.part), material.part.label)
    token = lookup_token(supervisor)
    new = workspace(supervisor, **target(case, "assembly")).assembly.start_token
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            lookup(actor=supervisor, token=token, identifier=case.number)
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            verify(**form)
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            start_inventory(actor=supervisor, case_id=case.pk, token=new)


def test_pending_restart_cannot_supersede_a_match_it_did_not_show(
    case, material, supervisor, histotechnologist
):
    scope = target(case, "assembly")
    inventory_id = start(supervisor, case)
    token = workspace(supervisor, **scope).assembly.start_token
    args = scan_args(histotechnologist, scope, f"{case.number}-A-1")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            assert verify(**args).outcome == "matched"
            pending = waiting(pool, start_inventory, actor=supervisor, case_id=case.pk, token=token)
        with pytest.raises(ValidationError, match="inventory changed"):
            pending.result(timeout=20)
    progress = workspace(supervisor, **scope).assembly
    assert progress.inventory_id == inventory_id and progress.scanned == 1
    assert start(supervisor, case) != inventory_id
