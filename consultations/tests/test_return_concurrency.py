"""Recheck current authority, custody and return history after a PostgreSQL lock wait."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.acting import close_access
from clients.services import update_site
from consultations import return_selectors as selectors
from consultations import returns
from consultations.models import ReturnBatch, ReturnRevision
from custody.models import Action, CustodyEvent
from custody.tests.helpers import edit
from labels.tests.test_concurrency import waiting

from .arrivals import consultation_args as consultation_args
from .return_helpers import cancel, submit
from .return_helpers import mixed as mixed
from .return_helpers import outside as outside

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("second", ["retry", "changed", "other", "rollback"])
def test_simultaneous_dispatches_have_one_effective_send_per_item(
    supervisor, mixed, outside, second, make_user
):
    cancel(supervisor, mixed)
    actor = make_user("second-return", "supervisor")
    first = submit(supervisor, mixed, outside)
    if second == "retry":
        other = first
    elif second == "changed":
        other = first | {"carrier": "Other carrier"}
    else:
        other = submit(actor, mixed, outside)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            result = returns.record(**first)
            pending = waiting(pool, returns.record, **other)
            if second == "rollback":
                transaction.set_rollback(True)
        if second == "retry":
            assert pending.result(timeout=20) == result
        elif second == "rollback":
            assert pending.result(timeout=20).pk != result.pk
        else:
            with pytest.raises(ValidationError):
                pending.result(timeout=20)
    assert ReturnBatch.objects.get().lines.count() == 3
    assert CustodyEvent.objects.filter(action=Action.SENT).count() == 3
    assert ReturnRevision.objects.get().actor == (actor if second == "rollback" else supervisor)


@pytest.mark.parametrize("void_first", [False, True])
def test_void_and_detail_correction_use_the_same_reviewed_revision(
    supervisor, mixed, outside, void_first
):
    cancel(supervisor, mixed)
    returns.record(**submit(supervisor, mixed, outside))
    [batch] = selectors.options(supervisor, mixed.pk).batches
    common = dict(actor=supervisor, case_id=mixed.pk, batch_id=batch.pk, reason="Example change.")
    correction = dict(
        **common,
        token=batch.correct_token,
        returned_on=batch.current.returned_on,
        carrier="Another carrier",
    )
    decision = dict(**common, token=batch.void_token)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if void_first:
                returns.void(**decision)
                pending = waiting(pool, returns.correct, **correction)
            else:
                returns.correct(**correction)
                pending = waiting(pool, returns.void, **decision)
        with pytest.raises(ValidationError, match="changed"):
            pending.result(timeout=20)
    assert ReturnRevision.objects.count() == 2
    count = 3 if void_first else 0
    assert selectors.owed(supervisor, mixed.pk).count() == count
    assert CustodyEvent.objects.filter(action=Action.CORRECTED).count() == count


@pytest.mark.parametrize("change", ["actor", "site", "destination", "source"])
def test_recheck_after_access_directory_or_location_wait(
    supervisor, mixed, outside, referring_site, receiving_location, make_user, change
):
    cancel(supervisor, mixed)
    actor = make_user("return-writer", "supervisor")
    args = submit(actor, mixed, outside)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "actor":
                close_access([actor.pk])
                actor.groups.clear()
            elif change == "site":
                update_site(
                    actor=supervisor,
                    site_id=referring_site.pk,
                    expected_revision=1,
                    name="Renamed site",
                    reason="Example rename.",
                )
            elif change == "destination":
                edit(supervisor, outside, is_active=False)
            else:
                edit(supervisor, receiving_location, name="Renamed desk")
            pending = waiting(pool, returns.record, **args)
        with pytest.raises(PermissionDenied if change == "actor" else ValidationError):
            pending.result(timeout=20)
    assert not ReturnBatch.objects.exists()
    assert not CustodyEvent.objects.filter(action=Action.SENT).exists()


def test_retirement_waits_for_recorded_return(supervisor, mixed, outside):
    cancel(supervisor, mixed)
    args = submit(supervisor, mixed, outside)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            saved = returns.record(**args)
            pending = waiting(pool, edit, supervisor, outside, is_active=False)
        assert not pending.result(timeout=20).is_active
    assert saved.location_revision.is_active
    assert returns.record(**args) == saved
    [batch] = selectors.options(supervisor, mixed.pk).batches
    assert batch.void_token and batch.location == str(outside)
