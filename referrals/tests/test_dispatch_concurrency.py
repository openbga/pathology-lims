"""Separate PostgreSQL connections. Observe the lock wait before releasing its owner."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.acting import close_access
from cases.tests import issued
from custody.models import CustodyEvent
from custody.tests.helpers import edit, move
from labels.tests.test_concurrency import waiting
from referrals import directory, dispatch, returns
from referrals import dispatch_selectors as read
from referrals.models import Dispatch, DispatchRevision, ReturnAttempt
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, decision, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("second", ["retry", "changed", "competing", "rollback"])
def test_concurrent_send_is_atomic(case, material, supervisor, assistant, outside, second):
    first = sending(supervisor, case, outside, material.direct, material.uncut)
    other = sending(assistant, case, outside, material.direct, material.slide)
    if second == "retry":
        other = first
    if second == "changed":
        other = first | {"carrier": "Another example"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            request = dispatch.send(**first)
            pending = waiting(pool, dispatch.send, **other)
            if second == "rollback":
                transaction.set_rollback(True)
        if second == "retry":
            assert pending.result(timeout=20) == request
        elif second == "rollback":
            assert pending.result(timeout=20).pk != request.pk
        else:
            with pytest.raises(ValidationError):
                pending.result(timeout=20)
    assert Dispatch.objects.get().sequence == 1
    assert DispatchRevision.objects.get().actor == (
        assistant if second == "rollback" else supervisor
    )
    assert read.outstanding().count() == CustodyEvent.objects.count() == 2


@pytest.mark.parametrize("second", ["retry", "other", "void", "sibling"])
def test_one_match_per_line_even_with_simultaneous_returns(
    case,
    material,
    supervisor,
    assistant,
    outside,
    inside,
    second,
):
    request = dispatch.send(**sending(supervisor, case, outside, material.block, material.slide))
    first = scanning(supervisor, request, inside)
    other = scanning(assistant, request, inside, position=1 if second == "sibling" else 0)
    operation = returns.scan
    if second == "retry":
        other = first
    elif second == "void":
        other = decision(assistant, request, "void")
        operation = dispatch.void
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            matched = returns.scan(**first)
            pending = waiting(pool, operation, **other)
        if second == "retry":
            assert pending.result(timeout=20) == matched
        elif second == "sibling":
            assert pending.result(timeout=20).line_id != matched.line_id
        else:
            with pytest.raises(ValidationError):
                pending.result(timeout=20)
    count = 2 if second == "sibling" else 1
    assert (
        CustodyEvent.objects.filter(action="returned").count()
        == ReturnAttempt.objects.count()
        == count
    )
    assert read.outstanding().count() == 2 - count


@pytest.mark.parametrize("change", ["actor", "place", "catalog", "head", "case"])
def test_send_rechecks_authority_and_evidence_after_wait(
    case, material, supervisor, assistant, outside, inside, change
):
    fields = sending(assistant, case, outside, material.block)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "actor":
                close_access([assistant.pk])
                assistant.groups.clear()
            elif change == "place":
                edit(supervisor, outside.location_revision.location, is_active=False)
            elif change == "catalog":
                directory.update_laboratory(
                    actor=supervisor,
                    laboratory_id=outside.laboratory_id,
                    expected_revision=outside.revision,
                    name="Updated synthetic laboratory",
                    address=outside.address,
                    location_revision_id=outside.location_revision_id,
                    is_active=True,
                    reason="Reviewed.",
                )
            elif change == "head":
                move(supervisor, case, material.block, inside.location)
            else:
                issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Example duplicate.")
            pending = waiting(pool, dispatch.send, **fields)
        with pytest.raises(PermissionDenied if change == "actor" else ValidationError):
            pending.result(timeout=20)
    assert not Dispatch.objects.exists()


@pytest.mark.parametrize("change", ["void", "correction", "cancel", "location"])
def test_return_rechecks_the_selected_line_after_wait(
    case, material, outside, inside, supervisor, assistant, change
):
    request = dispatch.send(**sending(supervisor, case, outside, material.slide))
    scan = scanning(assistant, request, inside)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "void":
                dispatch.void(**decision(supervisor, request, "void"))
            elif change == "cancel":
                dispatch.cancel(**decision(supervisor, request, "cancel"))
            elif change == "correction":
                dispatch.correct(**correction(supervisor, request, carrier="Updated"))
            else:
                edit(supervisor, inside.location, is_active=False)
            pending = waiting(pool, returns.scan, **scan)
        with pytest.raises(ValidationError):
            pending.result(timeout=20)
    assert not ReturnAttempt.objects.exists()
    assert read.outstanding().exists() == (change != "void")


def test_concurrent_corrections_do_not_overwrite(case, material, supervisor, assistant, outside):
    request = dispatch.send(**sending(supervisor, case, outside, material.block))
    left = correction(supervisor, request, test="First wording")
    right = correction(assistant, request, test="Second wording")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first = dispatch.correct(**left)
            pending = waiting(pool, dispatch.correct, **right)
        with pytest.raises(ValidationError):
            pending.result(timeout=20)
    assert request.revisions.count() == 2 and request.revisions.get(sequence=2) == first


def test_snapshot_isolation_cannot_hide_changes(case, material, supervisor, outside):
    fields = sending(supervisor, case, outside, material.block)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            dispatch.send(**fields)
    assert not Dispatch.objects.exists()
