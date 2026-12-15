"""Real lock waits keep selection, counted work and evidence in commit order."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections, transaction

from accounts.acting import ACCESS_GATE, INT4
from cytology.models import RescreenDraw, RescreenEnrollment, RescreenResult
from cytology.primary import record_primary
from cytology.rescreen import (
    draw_due,
    draw_pending,
    record_rescreen,
    rescreen_state,
    review,
    set_rescreen_policy,
)
from histology.tests.conftest import he as he
from jobs.actor import system_account
from reports.tests.gynecology_helpers import supervise
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from .primary_helpers import choices, form, screen
from .rescreen_helpers import configure, rescreen_form
from .test_primary import offered as offered
from .test_rescreen import independent as independent
from .test_rescreen_selection import expire_group
from .test_rescreen_selection import new_case as new_case
from .workload_helpers import admin as admin
from .workload_helpers import assess, declare, policy, state

pytestmark = pytest.mark.django_db(transaction=True)


def competing(first, second, *, failure=None, rollback=False):
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first()
            pid, waiting = submit(pool, second)
            wait_for_block(pid, backend_pid(), waiting)
            if rollback:
                transaction.set_rollback(True)
        if failure:
            with pytest.raises(failure) as error:
                waiting.result(timeout=WAIT)
            return error.value
        return waiting.result(timeout=WAIT)


@pytest.mark.parametrize("policy_first", [True, False])
def test_first_setup_and_enrollment_have_one_outcome(
    admin, screener, new_case, offered, policy_first
):
    case = new_case()
    start = partial(configure, admin)
    add = partial(record_primary, **form(screener, case, *offered))
    if policy_first:
        competing(start, add)
    else:
        competing(add, start)
    enrolled = RescreenEnrollment.objects.get()
    assert enrolled.case == case and enrolled.primary.recorded_by == screener
    assert rescreen_state(case.pk).stage == ("draw" if policy_first else "waiting")
    if not policy_first:
        assert RescreenDraw.objects.get().cause == "setup"


@pytest.mark.parametrize("close_first", [True, False])
@pytest.mark.parametrize("cause", ["manual", "policy"])
def test_early_draw_or_percentage_change_and_enrollment_observe_each_other(
    admin, screener, new_case, offered, close_first, cause
):
    policy = configure(admin, 100)
    first, next_case = new_case(), new_case()
    screen(screener, first, *offered)
    if cause == "manual":
        close = partial(
            draw_due,
            draw_pending,
            actor=screener,
            case_id=first.pk,
            expected_group=review(screener, first.pk).expected_group,
        )
    else:
        close = partial(
            set_rescreen_policy,
            actor=admin,
            percent=10,
            expected_revision=1,
            reason="Change after a pending group.",
        )
    add = partial(record_primary, **form(screener, next_case, *offered))
    if close_first:
        competing(close, add)
        assert rescreen_state(next_case.pk).stage == "draw"
        assert RescreenDraw.objects.get().members == 1
        assert (rescreen_state(next_case.pk).policy_id == policy.pk) == (cause == "manual")
    elif cause == "manual":
        error = competing(add, close, failure=ValidationError)
        assert error.code == "stale" and not RescreenDraw.objects.exists()
        assert all(rescreen_state(c.pk).stage == "draw" for c in (first, next_case))
    else:
        competing(add, close)
        assert RescreenDraw.objects.get().members == 2
        assert all(rescreen_state(c.pk).stage == "waiting" for c in (first, next_case))
    assert RescreenEnrollment.objects.count() == 2


@pytest.mark.parametrize("rollback", [True, False])
def test_last_personal_slot_cannot_be_taken_by_two_reviews(
    admin, screener, supervisor, independent, new_case, offered, rollback
):
    cases = (new_case(), new_case())
    for case in cases:
        screen(screener, case, *offered)
    configure(admin)
    policy(admin, 1)
    assess(supervise(supervisor), independent, 1)
    declare(independent)
    first, second = (partial(record_rescreen, **rescreen_form(independent, case)) for case in cases)
    if rollback:
        competing(first, second, rollback=True)
    else:
        error = competing(first, second, failure=ValidationError)
        assert error.code == "workload_exceeded"
    saved = RescreenResult.objects.get()
    assert saved.case == cases[int(rollback)]
    assert state(independent)["slide_count"] == 1


@pytest.mark.parametrize("change", ["grant", "primary", "review"])
def test_waiting_result_rechecks_permission_case_and_prior_result(
    admin, screener, supervisor, independent, new_case, offered, change
):
    case = new_case()
    screen(screener, case, *offered)
    configure(admin)
    write = partial(record_rescreen, **rescreen_form(independent, case))
    if change == "grant":
        competing(independent.user_permissions.clear, write, failure=PermissionDenied)
    else:
        other = write
        if change == "primary":
            other = partial(
                screen,
                screener,
                case,
                *choices(supervisor, suffix="B"),
                action="correct",
                reason="Updated choice.",
            )
        error = competing(other, write, failure=ValidationError)
        assert error.code == "stale"
    assert RescreenResult.objects.count() == int(change == "review")


def test_competing_tenth_members_close_one_group_and_open_the_next(
    admin, screener, offered, new_case, make_user
):
    configure(admin)
    for _ in range(9):
        screen(screener, new_case(), *offered)
    tenth, eleventh = new_case(), new_case()
    other = make_user("second-screener", "cytotechnologist")
    competing(
        partial(record_primary, **form(screener, tenth, *offered)),
        partial(record_primary, **form(other, eleventh, *offered)),
    )
    group = RescreenDraw.objects.get()
    assert group.cause == "full" and group.members == 10 and group.quota == 1
    assert set(
        RescreenEnrollment.objects.filter(group_id=group.group_id).values_list("pk", flat=True)
    ) == set(group.ranking)
    assert rescreen_state(tenth.pk).draw_id == group.pk
    assert rescreen_state(eleventh.pk).stage == "draw"
    assert RescreenEnrollment.objects.count() == 11


@pytest.mark.parametrize("blocked", ["actor", "selection"])
def test_job_at_exact_deadline_defers_busy_records_without_waiting(
    admin, screener, offered, new_case, blocked
):
    configure(admin)
    case = new_case()
    screen(screener, case, *offered)
    actor = system_account()
    with transaction.atomic():
        expire_group(boundary=True)
        other = connections.create_connection("default")
        try:
            other.set_autocommit(False)
            with other.cursor() as holder:
                if blocked == "actor":
                    holder.execute(
                        "SELECT pg_advisory_xact_lock(%s, %s)", [ACCESS_GATE, actor.pk % INT4]
                    )
                else:
                    holder.execute("SELECT cytology_hold_selection()")
            with transaction.get_connection().cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '2s'")
            assert draw_due() == {"draws": 0, "busy": 1}
            assert not RescreenDraw.objects.exists()
        finally:
            other.close()
        assert draw_due() == {"draws": 1}
        assert RescreenDraw.objects.get().recorded_by == actor
        # Discard the test-only deadline function as well as its draw.
        transaction.set_rollback(True)
