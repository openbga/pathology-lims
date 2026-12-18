"""Only a current independent review and any required decision can release a selection."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection

from cases.selectors import open_cases
from cases.tests.test_correction_services import correct_part, move
from cases.tests.test_correction_services import other_patient as other_patient
from cytology.models import (
    RescreenDecision,
    RescreenDraw,
    RescreenEnrollment,
    RescreenMark,
    RescreenPolicy,
    RescreenResult,
)
from cytology.primary import primary_queue, primary_state
from cytology.rescreen import (
    draw_pending,
    mark_higher_risk,
    policy_history,
    record_rescreen,
    rescreen_state,
    review,
    set_rescreen_policy,
)
from histology.tests.conftest import he as he
from reports.tests.gynecology_helpers import supervise

from .primary_helpers import choices, grant, ready_case, revise, screen
from .rescreen_helpers import authorize, configure, decide, draw, rescreen, rescreen_form
from .test_primary import marked as marked
from .test_primary import offered as offered
from .workload_helpers import admin as admin
from .workload_helpers import state

pytestmark = pytest.mark.django_db


@pytest.fixture
def independent(billing):
    return authorize(billing)


def mark(user, case):
    return mark_higher_risk(
        actor=user,
        case_id=case.pk,
        evidence=review(user, case.pk).mark_evidence,
        reason="Example late entry.",
    )


def test_pending_group_blocks_both_routes_then_agreement_restores_direct(
    admin, screener, marked, offered, supervisor, independent
):
    configure(admin)
    grant(supervisor, screener)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    first = screen(screener, marked, *offered)
    assert primary_state(marked.pk).route == "direct"
    pending = rescreen_state(marked.pk)
    assert pending.stage == "draw" and pending.deadline and not pending.route
    assert not pending.selected_at
    direct = open_cases(screener).filter(primary_queue("direct", screener.pk))
    assert not direct.exists() and not review(independent, marked.pk).evidence
    closed = draw(independent, marked)
    assert closed.winners == [pending.enrollment_id]
    selected = rescreen_state(marked.pk)
    assert selected.stage == "waiting" and selected.selected_at == closed.recorded_at
    assert not selected.route and not direct.exists()
    result = rescreen(independent, marked)
    assert result.primary == first and result.number == 1 and result.recorded_by == independent
    assert result.patient_id == first.patient_id
    assert result.audit_event.after == {"case": marked.pk, "number": 1, "previous": None}
    assert result.audit_event.reason == ""
    clear = rescreen_state(marked.pk)
    assert clear.stage == "clear" and clear.route == "direct"
    assert clear.result_id == result.pk and clear.recorded_at == result.recorded_at
    assert clear.interpretation_id == clear.effective_interpretation_id == offered[0].pk
    assert direct.get() == marked.pk and state(independent)["slide_count"] == 2


def test_setup_selects_every_open_prior_negative_and_retains_a_changed_category(
    admin,
    screener,
    marked,
    offered,
    supervisor,
    independent,
    accessioner,
    accession_args,
    histotechnologist,
    he,
):
    second = ready_case(accessioner, accession_args, screener, histotechnologist, he)
    original = screen(screener, marked, *offered)
    screen(screener, second, *offered)
    positive = choices(supervisor, is_negative=False, allow_release=False, suffix="B")
    current = screen(screener, marked, *positive, action="correct", reason="Correction.")
    assert rescreen_state(marked.pk).stage == "setup"
    assert not review(independent, marked.pk).evidence
    configure(admin)
    group = RescreenDraw.objects.get()
    assert group.cause == "setup" and group.members == 2 and group.quota == 1
    assert set(group.mandatory) == set(group.ranking)
    assert not RescreenMark.objects.exists()
    assert RescreenEnrollment.objects.get(case=marked).primary == original
    assert all(rescreen_state(c.pk).stage == "waiting" for c in (marked, second))
    result = rescreen(independent, marked, offered[0])
    assert result.primary == current
    assert rescreen_state(marked.pk).stage == "changed"
    final = decide(supervise(supervisor), marked)
    released = rescreen_state(marked.pk)
    assert released.stage == "clear" and released.route == "confirmation"
    assert released.decision_id == final.pk and released.result_id == result.pk
    assert released.interpretation_id == offered[0].pk


def test_explicit_grants_policy_version_and_no_setting_by_default(
    admin, screener, marked, offered, independent, supervisor, make_user, clinic
):
    assert not policy_history(admin)
    assert not RescreenPolicy.objects.exists()
    screen(screener, marked, *offered)
    assert rescreen_state(marked.pk).stage == "setup"
    assert not review(independent, marked.pk).expected_group
    with pytest.raises(PermissionDenied):
        policy_history(independent)
    for user in (screener, independent, supervise(supervisor), make_user("outside", client=clinic)):
        with pytest.raises(PermissionDenied):
            configure(user)
    for value in (None, True, "10", 9, 10.5, 101):
        with pytest.raises(ValidationError):
            configure(admin, value)
    first = configure(admin)
    for change in (
        {"expected_revision": 0},
        {"expected_revision": True},
        {"percent": 10},
        {"reason": "  "},
        {"reason": "x" * 1001},
    ):
        values = dict(actor=admin, percent=100, expected_revision=1, reason="Updated example.")
        with pytest.raises(ValidationError):
            set_rescreen_policy(**(values | change))
    assert policy_history(admin) == (first,)
    assert first.audit_event.after == {"sequence": 1, "previous": None}
    assert first.audit_event.reason == ""
    data = rescreen_form(independent, marked)
    for actor in (
        admin,
        supervisor,
        authorize(screener),
        authorize(make_user("portal", client=clinic)),
        authorize(make_user("owner", is_superuser=True, is_staff=True)),
    ):
        with pytest.raises((PermissionDenied, ValidationError)):
            record_rescreen(**(data | {"actor": actor}))
    assert not review(screener, marked.pk).evidence
    independent.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        record_rescreen(**data)
    with pytest.raises(PermissionDenied):
        review(independent, marked.pk)
    assert not RescreenResult.objects.exists()


def test_unmarked_other_category_has_no_obligation_and_cannot_be_flagged(
    marked, screener, supervisor, independent
):
    other = choices(supervisor, is_negative=False, allow_release=False)
    with pytest.raises(ValidationError):
        screen(screener, marked, *other, higher_risk=True)
    first = screen(screener, marked, *other)
    assert first.number == 1
    unchanged = rescreen_state(marked.pk)
    assert unchanged.route == "confirmation" and unchanged.stage == "clear"
    assert unchanged.enrollment_id is None and unchanged.enrolled_by_id is None
    assert not review(screener, marked.pk).mark_evidence
    assert not review(independent, marked.pk).primary
    with pytest.raises(ValidationError):
        mark(screener, marked)
    assert not RescreenMark.objects.exists()


def test_replacement_void_and_repeat_keep_selection_and_independent_authors(
    admin, screener, marked, offered, independent, make_user, supervisor
):
    configure(admin)
    first = screen(screener, marked, *offered, higher_risk=True)
    hold = RescreenMark.objects.get()
    assert hold.recorded_by == screener and hold.primary == first and not hold.reason
    assert hold.audit_event.after == {"case": marked.pk, "number": 1, "previous": None}
    assert not hold.audit_event.reason
    draw(screener, marked)
    old = rescreen_form(independent, marked)
    void = screen(screener, marked, action="void", reason="Incorrect entry.")
    assert rescreen_state(marked.pk).stage == "screen"
    with pytest.raises(ValidationError):
        record_rescreen(**old)
    other = authorize(make_user("new-screener", "cytotechnologist"))
    replacement = screen(other, marked, *offered, reason="Replacement after void.")
    assert replacement.previous == void
    assert not review(authorize(screener), marked.pk).evidence
    assert not review(other, marked.pk).evidence
    assert not review(other, marked.pk).mark_evidence
    current = rescreen(independent, marked)
    assert current.primary == replacement
    assert state(independent)["slide_count"] == 2
    alternative = choices(supervisor, suffix="B")
    correction = screen(other, marked, *alternative, action="correct", reason="Updated entry.")
    assert rescreen_state(marked.pk).result_id is None
    assert rescreen_state(marked.pk).stage == "waiting"
    again = rescreen(independent, marked)
    assert again.primary == correction and again.previous == current
    assert state(independent)["slide_count"] == 4
    assert RescreenMark.objects.get() == hold and RescreenEnrollment.objects.get().primary == first
    assert RescreenDraw.objects.count() == 1


def test_different_negative_requires_decision_after_correction_or_void(
    admin, screener, marked, offered, independent, supervisor, make_user
):
    configure(admin)
    grant(supervisor, screener)
    first = screen(screener, marked, *offered)
    draw(screener, marked)
    alternative = choices(supervisor, suffix="B")[0]
    third = choices(supervisor, suffix="C")[0]
    result = rescreen(independent, marked, alternative)
    assert rescreen_state(marked.pk).stage == "changed"
    assert not rescreen_state(marked.pk).route
    assert not review(
        authorize(make_user("colleague", "supervisor")), marked.pk
    ).correction_evidence
    with pytest.raises(PermissionDenied):
        decide(independent, marked)
    supervisor = supervise(supervisor)
    for invalid in ({"interpretation": third}, {"reason": "  "}):
        with pytest.raises(ValidationError):
            decide(supervisor, marked, **invalid)
    corrected = rescreen(independent, marked, offered[0], action="correct")
    assert corrected.previous == result and rescreen_state(marked.pk).stage == "changed"
    withdrawn = rescreen(independent, marked, action="void")
    assert withdrawn.previous == corrected and withdrawn.interpretation_id is None
    waiting = rescreen_state(marked.pk)
    assert waiting.stage == "waiting" and not waiting.route
    assert waiting.recorded_at == withdrawn.recorded_at
    assert state(independent)["slide_count"] == 2
    agreement = rescreen(independent, marked)
    assert agreement.previous == withdrawn
    assert rescreen_state(marked.pk).stage == "changed"
    acknowledged = decide(supervisor, marked)
    assert acknowledged.result == agreement and acknowledged.primary == first
    assert acknowledged.interpretation == offered[0]
    assert not review(supervisor, marked.pk).decision_evidence
    assert rescreen_state(marked.pk).route == "confirmation"
    assert state(independent)["slide_count"] == 4
    assert len(review(supervisor, marked.pk).results) == 4


def test_supervisor_can_choose_primary_then_correct_decision_but_cannot_restore_direct(
    admin, screener, marked, offered, independent, supervisor
):
    configure(admin)
    grant(supervisor, screener)
    screen(screener, marked, *offered)
    draw(screener, marked)
    second = choices(supervisor, suffix="B")[0]
    rescreen(independent, marked, second)
    # The decision is a separate attributed action. Its grant implies no signing rights.
    first = decide(supervise(independent), marked, offered[0])
    restored = rescreen_state(marked.pk)
    assert restored.route == "confirmation" and restored.interpretation_id == offered[0].pk
    with pytest.raises(ValidationError) as unchanged:
        decide(independent, marked, offered[0])
    assert unchanged.value.code == "unchanged"
    final = decide(independent, marked)
    assert final.previous == first and final.recorded_by == independent
    assert final.audit_event.after == {"case": marked.pk, "number": 2, "previous": first.pk}
    assert not final.audit_event.reason and not final.audit_event.before
    active = rescreen_state(marked.pk)
    assert active.stage == "clear" and active.route == "confirmation"
    assert active.decision_id == final.pk and active.interpretation_id == second.pk
    assert state(independent)["slide_count"] == 2
    assert RescreenDecision.objects.count() == 2


def test_incompatible_choice_edit_and_undone_edit_require_new_work(
    admin, screener, marked, offered, independent, supervisor
):
    configure(admin)
    primary = screen(screener, marked, *offered)
    draw(screener, marked)
    secondary = choices(supervisor, suffix="B")[0]
    first = rescreen(independent, marked, secondary)
    new = revise(supervisor, secondary, position=1)
    assert rescreen_state(marked.pk).result_effective_id == new.pk
    changed = revise(supervisor, new, wording="Changed example.")
    revise(supervisor, changed, wording=secondary.wording)
    current = rescreen_state(marked.pk)
    assert current.covered and current.stage == "waiting" and current.result_id is None
    assert current.primary_id == primary.pk and not current.route
    second = rescreen(independent, marked)
    assert second.previous == first and rescreen_state(marked.pk).stage == "changed"
    decide(supervise(supervisor), marked)
    assert rescreen_state(marked.pk).route == "confirmation"


def test_decision_and_result_evidence_cannot_move_between_cases_or_be_replayed(
    admin, screener, marked, offered, independent, supervisor, cyto_case
):
    configure(admin)
    screen(screener, marked, *offered)
    reading = review(independent, marked.pk)
    draw(screener, marked)
    for other in (marked, cyto_case):
        with pytest.raises(ValidationError):
            draw_pending(actor=independent, case_id=other.pk, expected_group=reading.expected_group)
    assert review(independent, cyto_case.pk) is None
    data = rescreen_form(independent, marked, choices(supervisor, suffix="B")[0])
    for bogus in (
        {"case_id": cyto_case.pk},
        {"evidence": ""},
        {"evidence": "\ud800" * 64},
        {"evidence": None},
        {"action": "correct"},
        {"action": []},
        {"action": "void"},
        {"interpretation_id": True},
        {"interpretation_id": offered[1].pk},
        {"interpretation_id": 2**62},
        {"reason": "\x00"},
    ):
        with pytest.raises(ValidationError):
            record_rescreen(**(data | bogus))
    record_rescreen(**data)
    with pytest.raises(ValidationError):
        record_rescreen(**data)
    second = supervise(supervisor)
    old = review(second, marked.pk).decision_evidence
    rescreen(independent, marked, action="correct")
    with pytest.raises(ValidationError):
        decide(second, marked, evidence=old)
    assert not RescreenDecision.objects.exists()


def test_rescreen_and_decision_hold_only_the_current_patient_key_after_a_move(
    admin, screener, marked, offered, independent, supervisor, patient, other_patient
):
    screen(screener, marked, *offered)
    configure(admin)
    alternative = choices(supervisor, suffix="B")[0]
    old = rescreen_form(independent, marked, alternative)
    assert old["evidence"]
    move(supervisor, marked, patient, other_patient)
    screen(screener, marked, *offered, reason="Updated patient link.")
    with pytest.raises(ValidationError) as stale:
        record_rescreen(**old)
    assert stale.value.code == "stale"

    locks = []

    def track(execute, sql, params, many, context):
        if "patients_patient" in sql:
            assert sql.startswith('SELECT "id" FROM "patients_patient" WHERE "id" = ANY(%s)')
            assert sql.endswith("FOR SHARE")
            locks.append(params[0])
        return execute(sql, params, many, context)

    supervise(admin)
    with connection.execute_wrapper(track):
        fresh = rescreen_form(independent, marked, alternative)
        with pytest.raises(PermissionDenied):
            record_rescreen(**(fresh | {"actor": admin}))
        assert not locks
        result = record_rescreen(**fresh)
        with pytest.raises(PermissionDenied):
            decide(independent, marked)
        assert locks == [[other_patient.pk]]
        decision = decide(admin, marked)
    assert locks == [[other_patient.pk], [other_patient.pk]]
    assert result.patient_id == decision.patient_id == other_patient.pk
    assert decision.result_id == result.pk


def test_material_change_needs_new_primary_and_review_without_losing_open_discrepancy(
    admin, screener, marked, offered, independent, supervisor, accessioner
):
    screen(screener, marked, *offered)
    configure(admin)
    first = rescreen(independent, marked, choices(supervisor, suffix="B")[0])
    assert rescreen_state(marked.pk).stage == "changed"
    correct_part(accessioner, marked, marked.parts.first(), site_text="Changed example source")
    blocked = rescreen_state(marked.pk)
    assert not blocked.covered and blocked.stage == "screen" and blocked.result_id is None
    assert not review(supervise(supervisor), marked.pk).decision_evidence
    screen(screener, marked, *offered, reason="Updated after the source change.")
    assert rescreen_state(marked.pk).stage == "waiting"
    second = rescreen(independent, marked)
    assert second.previous == first and second.primary_id != first.primary_id
    assert rescreen_state(marked.pk).stage == "changed"
    decide(supervisor, marked)
    assert rescreen_state(marked.pk).route == "confirmation"
