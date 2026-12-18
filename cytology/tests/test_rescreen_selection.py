"""Closed groups, mandatory cases and immutable decisions about membership."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection

from cases.tests.test_correction_services import cancel
from cytology.models import RescreenDraw, RescreenEnrollment, RescreenMark
from cytology.rescreen import (
    draw_due,
    draw_pending,
    mark_higher_risk,
    rescreen_state,
    review,
    set_rescreen_policy,
)
from histology.tests.conftest import he as he
from jobs.actor import system_account_id
from jobs.models import JobOutcome
from jobs.runner import run

from .primary_helpers import ready_case, screen
from .rescreen_helpers import configure, draw
from .test_primary import offered as offered
from .test_rescreen import independent as independent
from .test_rescreen import mark
from .workload_helpers import admin as admin

pytestmark = pytest.mark.django_db


@pytest.fixture
def new_case(accessioner, accession_args, screener, histotechnologist, he):
    def build():
        return ready_case(accessioner, accession_args, screener, histotechnologist, he, parts=1)

    return build


def ordered_draw():
    """Fixed rank only in this test's rolled-back transaction."""
    with connection.cursor() as cursor:
        cursor.execute(
            """CREATE OR REPLACE FUNCTION cytology_rescreen_order(entries bigint[])
               RETURNS bigint[] LANGUAGE sql VOLATILE AS $$ SELECT entries $$"""
        )


def expire_group(*, boundary=False):
    """Move only the test's computed deadline. No stored history changes."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('cytology_pending_group()'::regprocedure)")
        source = cursor.fetchone()[0]
        expression = "min(e.recorded_at) + interval '1 hour'"
        assert expression in source
        deadline = "statement_timestamp()" if boundary else "min(e.recorded_at)"
        cursor.execute(source.replace(expression, deadline))


def test_ten_cases_two_flags_keep_original_winners_and_an_additional_random_member(
    admin, screener, offered, new_case, make_user
):
    configure(admin)
    ordered_draw()
    other = make_user("more-work", "cytotechnologist")
    cases = [new_case() for _ in range(10)]
    for i, case in enumerate(cases):
        screen(screener if i % 2 == 0 else other, case, *offered, higher_risk=i in (0, 9))
        if i < 9:
            assert not RescreenDraw.objects.exists()
            assert rescreen_state(case.pk).stage == "draw"
    group = RescreenDraw.objects.get()
    entries = list(RescreenEnrollment.objects.order_by("pk"))
    assert group.algorithm == 1 and group.cause == "full" and group.recorded_by == other
    assert group.ranking == [x.pk for x in entries]
    assert group.members == 10 and group.quota == 1
    assert group.winners == [entries[0].pk]
    assert group.mandatory == [entries[0].pk, entries[9].pk]
    assert group.replacements == [entries[1].pk]
    assert [i for i, c in enumerate(cases) if rescreen_state(c.pk).stage == "waiting"] == [0, 1, 9]
    assert group.audit_event.after == {"group": group.group_id}
    assert group.audit_event.reason == "" and group.audit_event.actor == other
    assert RescreenMark.objects.count() == 2
    assert not hasattr(review(screener, cases[0].pk).state, "ranking")


@pytest.mark.parametrize("percent, expected", [(10, 1), (34, 2), (100, 3)])
def test_early_partial_groups_round_up_and_bind_membership(
    admin, screener, independent, offered, new_case, percent, expected, supervisor
):
    configure(admin, percent)
    cases = [new_case() for _ in range(3)]
    screen(screener, cases[0], *offered)
    before = review(independent, cases[0].pk)
    first = RescreenEnrollment.objects.get()
    assert before.state.deadline == first.recorded_at + timedelta(hours=1)
    screen(screener, cases[1], *offered)
    with pytest.raises(ValidationError):
        draw_pending(actor=independent, case_id=cases[0].pk, expected_group=before.expected_group)
    screen(screener, cases[2], *offered)
    token = review(independent, cases[0].pk).expected_group
    with pytest.raises(ValidationError):
        draw_pending(actor=independent, case_id=cases[1].pk, expected_group=token)
    with pytest.raises(PermissionDenied):
        draw_pending(actor=supervisor, case_id=cases[0].pk, expected_group=token)
    result = draw_pending(actor=independent, case_id=cases[0].pk, expected_group=token)
    assert result.cause == "manual" and result.quota == len(result.winners) == expected
    assert result.members == 3 and len(set(result.ranking)) == 3
    assert not result.mandatory and not result.replacements
    assert sum(rescreen_state(case.pk).stage == "waiting" for case in cases) == expected
    with pytest.raises(ValidationError):
        draw_pending(actor=independent, case_id=cases[0].pk, expected_group=token)
    assert RescreenDraw.objects.count() == 1


def test_late_marks_add_the_next_ranked_open_member_until_exhausted(
    admin, screener, offered, new_case, accessioner, make_user
):
    ordered_draw()
    configure(admin)
    cases = [new_case() for _ in range(5)]
    for case in cases:
        screen(screener, case, *offered)
    drawn = draw(screener, cases[0])
    assert drawn.winners == drawn.ranking[:1]
    cancel(accessioner, cases[1])
    other = make_user("second-reader", "cytotechnologist")
    with pytest.raises(ValidationError):
        mark_higher_risk(
            actor=other,
            case_id=cases[0].pk,
            evidence=review(screener, cases[0].pk).mark_evidence,
            reason="Cannot mark another person's screening.",
        )
    outside = mark(screener, cases[4])
    assert not outside.supplement_id and not outside.exhausted
    assert rescreen_state(cases[4].pk).selected_at == outside.recorded_at
    first = mark(screener, cases[0])
    assert first.supplement_id == drawn.ranking[2]
    assert rescreen_state(cases[2].pk).selected_at == first.recorded_at
    second = mark(screener, cases[2])
    assert second.supplement_id == drawn.ranking[3]
    last = mark(screener, cases[3])
    assert last.exhausted and last.supplement_id is None
    assert not rescreen_state(cases[1].pk).selected_at
    assert all(rescreen_state(cases[i].pk).stage == "waiting" for i in (0, 2, 3, 4))
    assert RescreenDraw.objects.get().ranking == drawn.ranking
    assert first.audit_event.reason == "" and "supplement" not in str(first.audit_event.after)


def test_policy_change_closes_only_the_previous_group_at_its_own_rate(
    admin, screener, offered, new_case
):
    original = configure(admin, 100)
    cases = [new_case() for _ in range(3)]
    for case in cases[:2]:
        screen(screener, case, *offered)
    current = set_rescreen_policy(
        actor=admin, percent=10, expected_revision=1, reason="Revision for future entries."
    )
    old = RescreenDraw.objects.get()
    assert old.cause == "policy" and old.policy == original and old.quota == 2
    screen(screener, cases[2], *offered)
    assert rescreen_state(cases[2].pk).stage == "draw"
    assert rescreen_state(cases[2].pk).policy_id == current.pk
    assert rescreen_state(cases[0].pk).percent == original.percent


@pytest.mark.parametrize("cause", ["job", "next"])
def test_elapsed_group_closes_once_on_the_first_eligible_operation(
    admin, screener, offered, new_case, cause
):
    configure(admin)
    case = new_case()
    screen(screener, case, *offered)
    assert draw_due() == {"draws": 0} and system_account_id() is None
    expire_group()
    assert rescreen_state(case.pk).stage == "draw" and not rescreen_state(case.pk).route
    if cause == "job":
        (ran,) = run(only=["draw_rescreens"])
        assert ran.outcome == JobOutcome.SUCCEEDED and ran.counts == {"draws": 1}
        assert draw_due() == {"draws": 0}
        assert system_account_id() is not None
    else:
        later = new_case()
        screen(screener, later, *offered)
        assert rescreen_state(later.pk).stage == "draw"
    closed = RescreenDraw.objects.get()
    assert closed.recorded_by_id == (system_account_id() if cause == "job" else screener.pk)
    assert closed.cause == "expired" and closed.members == 1
    assert rescreen_state(case.pk).stage == "waiting"


def test_setup_members_are_never_counted_again_as_late_supplements(
    admin, screener, offered, new_case
):
    ordered_draw()
    first, second = new_case(), new_case()
    screen(screener, first, *offered)
    screen(screener, second, *offered)
    configure(admin)
    already_selected = rescreen_state(second.pk)
    later = mark(screener, first)
    assert later.exhausted and later.supplement_id is None
    assert rescreen_state(second.pk) == already_selected
