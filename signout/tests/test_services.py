"""Assigning and taking a case: who may, who may be given a case, the reason rules, a stale page,
typed arguments, the audit event and open cases only. Synthetic data only."""

import json

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q

from cases import status
from core.models import AuditEvent
from signout.models import Assignment
from signout.services import assign_case, take_case

pytestmark = pytest.mark.django_db

FAMILY_NAME = "Zzcasefamily"


@pytest.fixture
def admin_user(make_user):
    return make_user("admin-s", "admin")


@pytest.fixture
def portal(make_user, clinic):
    return make_user("portal-s", client=clinic)


@pytest.fixture
def inactive_supervisor(make_user):
    return make_user("super-off", "supervisor", is_active=False)


@pytest.fixture
def later_stage(ready_case):
    """A stage registered after Ready for review that `ready_case` has reached."""
    saved = list(status.STAGES)
    status.register_stage("signed_out_test", "Signed out (test)", Q(pk=ready_case.pk))
    yield "signed_out_test"
    status.STAGES[:] = saved


def events():
    return AuditEvent.objects.filter(object_type="signout.assignment")


def assert_nothing_written():
    assert not Assignment.objects.exists()
    assert not events().exists()


def first(actor, case, pathologist):
    return assign_case(actor=actor, case_id=case.pk, pathologist=pathologist.pk, seen=None)


def refused(message, call, error=ValidationError):
    with pytest.raises(error) as caught:
        call()
    text = " ".join(caught.value.messages)
    assert message in text
    return caught.value


# --- Who may assign -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["supervisor", "pathologists_assistant", "admin"])
def test_assigners_assign_an_unassigned_case(make_user, ready_case, pathologist, role):
    actor = make_user(f"assigner-{role}", role)
    made = first(actor, ready_case, pathologist)
    assert made.sequence == 1 and made.replaces_id is None and made.reason == ""
    assert made.pathologist_id == pathologist.pk and made.assigned_by_id == actor.pk
    assert not made.taken
    assert [e.action for e in events()] == ["case.assigned"]


@pytest.mark.parametrize(
    "role", ["pathologist", "histotechnologist", "client_services", "billing", None]
)
def test_other_roles_may_not_assign(make_user, ready_case, pathologist_two, role):
    actor = make_user("not-assigner", *([role] if role else []))
    with pytest.raises(PermissionDenied):
        first(actor, ready_case, pathologist_two)
    assert_nothing_written()


def test_a_portal_account_may_not_assign(portal, ready_case, pathologist):
    with pytest.raises(PermissionDenied):
        first(portal, ready_case, pathologist)
    assert_nothing_written()


def test_an_inactive_actor_may_not_assign(inactive_supervisor, ready_case, pathologist):
    with pytest.raises(PermissionDenied):
        first(inactive_supervisor, ready_case, pathologist)
    assert_nothing_written()


def test_an_actor_without_an_account_may_not_assign(ready_case, pathologist):
    from accounts.models import User

    with pytest.raises(PermissionDenied):
        first(User(), ready_case, pathologist)
    assert_nothing_written()


def test_an_actor_gone_from_the_database_may_not_assign(supervisor, ready_case, pathologist):
    from accounts.models import User

    with pytest.raises(PermissionDenied):
        first(User(pk=supervisor.pk + 9999), ready_case, pathologist)
    assert_nothing_written()


# --- Who may be given a case --------------------------------------------------------------------


def test_an_admin_only_account_is_not_a_pathologist(supervisor, ready_case, admin_user):
    error = refused("Pathologist role", lambda: first(supervisor, ready_case, admin_user))
    assert "pathologist" in error.message_dict
    assert_nothing_written()


def test_a_deactivated_pathologist_cannot_be_given_a_case(supervisor, ready_case, pathologist):
    pathologist.is_active = False
    pathologist.save()
    error = refused("active account", lambda: first(supervisor, ready_case, pathologist))
    assert "pathologist" in error.message_dict
    assert_nothing_written()


def test_a_portal_account_cannot_be_given_a_case(make_user, clinic, supervisor, ready_case):
    portal_pathologist = make_user("portal-patho", "pathologist", client=clinic)
    error = refused("active account", lambda: first(supervisor, ready_case, portal_pathologist))
    assert "pathologist" in error.message_dict
    assert_nothing_written()


def test_a_non_pathologist_staff_member_cannot_be_given_a_case(
    supervisor, ready_case, histotechnologist
):
    error = refused("Pathologist role", lambda: first(supervisor, ready_case, histotechnologist))
    assert "pathologist" in error.message_dict
    assert_nothing_written()


def test_an_unknown_pathologist_is_refused(supervisor, ready_case):
    with pytest.raises(ValidationError) as caught:
        assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=987654, seen=None)
    assert "pathologist" in caught.value.message_dict
    assert_nothing_written()


def test_a_pathologist_may_also_hold_other_roles(make_user, supervisor, ready_case):
    both = make_user("patho-admin", "pathologist", "admin")
    assert first(supervisor, ready_case, both).pathologist_id == both.pk


# --- The reason ---------------------------------------------------------------------------------


@pytest.fixture
def assigned(supervisor, ready_case, pathologist):
    return first(supervisor, ready_case, pathologist)


@pytest.mark.parametrize("reason", ["", "   ", "\n\t "])
def test_reassignment_needs_a_reason(supervisor, ready_case, pathologist_two, assigned, reason):
    error = refused(
        "reason",
        lambda: assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist_two.pk,
            seen=assigned.pk,
            reason=reason,
        ),
    )
    assert "reason" in error.message_dict
    assert Assignment.objects.count() == 1 and events().count() == 1


def test_a_missing_reason_means_none_given(supervisor, ready_case, pathologist_two, assigned):
    with pytest.raises(ValidationError):
        assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist_two.pk,
            seen=assigned.pk,
            reason=None,
        )


def test_a_first_assignment_takes_no_reason(supervisor, ready_case, pathologist):
    error = refused(
        "without a reason",
        lambda: assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist.pk,
            seen=None,
            reason="Because.",
        ),
    )
    assert "reason" in error.message_dict
    assert_nothing_written()


def test_a_reason_is_limited_to_a_thousand_characters(
    supervisor, ready_case, pathologist_two, assigned
):
    def attempt(reason):
        return assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist_two.pk,
            seen=assigned.pk,
            reason=reason,
        )

    refused("1000 characters", lambda: attempt("x" * 1001))
    assert Assignment.objects.count() == 1
    assert len(attempt("x" * 1000).reason) == 1000


def test_the_same_pathologist_again_is_refused(supervisor, ready_case, pathologist, assigned):
    refused(
        "already",
        lambda: assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist.pk,
            seen=assigned.pk,
            reason="Again.",
        ),
    )
    assert Assignment.objects.count() == 1 and events().count() == 1


def test_a_reassignment_is_chained_and_attributed(
    assistant, supervisor, ready_case, pathologist, pathologist_two, assigned
):
    made = assign_case(
        actor=assistant,
        case_id=ready_case.pk,
        pathologist=pathologist_two.pk,
        seen=assigned.pk,
        reason="  Leave.  ",
    )
    assert made.replaces_id == assigned.pk and made.sequence == 2
    assert made.assigned_by_id == assistant.pk and made.pathologist_id == pathologist_two.pk
    assert made.reason == "Leave."
    assert made.assigned_at >= assigned.assigned_at
    assert Assignment.objects.get(pk=made.pk).assigned_at == made.assigned_at
    third = assign_case(
        actor=supervisor,
        case_id=ready_case.pk,
        pathologist=pathologist.pk,
        seen=made.pk,
        reason="Back.",
    )
    assert (third.sequence, third.replaces_id) == (3, made.pk)


def test_the_assignee_may_be_given_as_an_account(supervisor, ready_case, pathologist):
    made = assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist, seen=None)
    assert made.pathologist_id == pathologist.pk


# --- A stale page -------------------------------------------------------------------------------


def test_seen_none_when_an_assignment_exists_is_stale(
    supervisor, ready_case, pathologist_two, assigned
):
    refused(
        "changed after this page was drawn",
        lambda: assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist_two.pk,
            seen=None,
            reason="Leave.",
        ),
    )
    assert Assignment.objects.count() == 1 and events().count() == 1


def test_an_old_seen_after_reassignment_is_stale(
    supervisor, ready_case, pathologist, pathologist_two, assigned
):
    assign_case(
        actor=supervisor,
        case_id=ready_case.pk,
        pathologist=pathologist_two.pk,
        seen=assigned.pk,
        reason="Leave.",
    )
    refused(
        "changed after this page was drawn",
        lambda: assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist.pk,
            seen=assigned.pk,
            reason="Back.",
        ),
    )
    assert Assignment.objects.count() == 2 and events().count() == 2


def test_seen_set_when_the_case_has_none_is_stale(supervisor, ready_case, pathologist):
    refused(
        "changed after this page was drawn",
        lambda: assign_case(
            actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=12345
        ),
    )
    assert_nothing_written()


def test_the_stale_message_says_who_has_the_case(
    supervisor, ready_case, pathologist, pathologist_two, assigned
):
    with pytest.raises(ValidationError) as caught:
        assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist_two.pk,
            seen=None,
            reason="x",
        )
    assert "patho" in " ".join(caught.value.messages) and "super" in " ".join(caught.value.messages)


# --- Taking a case ------------------------------------------------------------------------------


def test_a_pathologist_takes_an_unassigned_case(pathologist, ready_case):
    made = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    assert made.assigned_by_id == pathologist.pk == made.pathologist_id
    assert made.taken and made.sequence == 1 and made.replaces_id is None
    assert [e.action for e in events()] == ["case.taken"]


def test_taking_over_a_colleagues_case_needs_a_reason(
    supervisor, pathologist, pathologist_two, ready_case
):
    colleague = first(supervisor, ready_case, pathologist_two)
    error = refused(
        "reason",
        lambda: take_case(actor=pathologist, case_id=ready_case.pk, seen=colleague.pk),
    )
    assert "reason" in error.message_dict
    assert Assignment.objects.count() == 1
    made = take_case(
        actor=pathologist, case_id=ready_case.pk, seen=colleague.pk, reason="Covering."
    )
    assert made.taken and made.replaces_id == colleague.pk and made.sequence == 2
    # In the chain's order: audit event ids are random and a pinned clock gives one instant.
    ordered = sorted(events(), key=lambda event: event.after["sequence"])
    assert [e.action for e in ordered] == [
        "case.assigned",
        "case.taken_over",
    ]


def test_taking_ones_own_case_again_is_refused(pathologist, ready_case):
    mine = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    refused(
        "already",
        lambda: take_case(
            actor=pathologist, case_id=ready_case.pk, seen=mine.pk, reason="Mine again."
        ),
    )
    assert Assignment.objects.count() == 1


def test_a_stale_take_is_refused(supervisor, pathologist, pathologist_two, ready_case):
    first(supervisor, ready_case, pathologist_two)
    refused(
        "changed after this page was drawn",
        lambda: take_case(actor=pathologist, case_id=ready_case.pk, seen=None),
    )
    assert Assignment.objects.count() == 1


def test_a_first_take_takes_no_reason(pathologist, ready_case):
    refused(
        "without a reason",
        lambda: take_case(actor=pathologist, case_id=ready_case.pk, seen=None, reason="Mine."),
    )
    assert_nothing_written()


def test_the_pathologist_role_itself_is_needed_to_take(
    supervisor, admin_user, ready_case, make_user
):
    for actor in (supervisor, admin_user, make_user("assistant-t", "pathologists_assistant")):
        with pytest.raises(PermissionDenied):
            take_case(actor=actor, case_id=ready_case.pk, seen=None)
    assert_nothing_written()


def test_a_deactivated_pathologist_cannot_take(pathologist, ready_case):
    pathologist.is_active = False
    pathologist.save()
    with pytest.raises(PermissionDenied):
        take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    assert_nothing_written()


def test_a_portal_account_cannot_take(make_user, clinic, ready_case):
    portal_pathologist = make_user("portal-patho2", "pathologist", client=clinic)
    with pytest.raises(PermissionDenied):
        take_case(actor=portal_pathologist, case_id=ready_case.pk, seen=None)
    assert_nothing_written()


# --- Typed arguments ----------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [True, False, "1", 1.0, None, 0, -1, 2**63, [1], b"1"])
def test_a_case_must_be_a_real_integer_id(supervisor, pathologist, bad):
    with pytest.raises(ValidationError):
        assign_case(actor=supervisor, case_id=bad, pathologist=pathologist.pk, seen=None)
    with pytest.raises(ValidationError):
        take_case(actor=pathologist, case_id=bad, seen=None)
    assert_nothing_written()


@pytest.mark.parametrize("bad", [True, "1", 1.5, 0, -3, 2**63])
def test_the_pathologist_must_be_a_real_integer_id(supervisor, ready_case, bad):
    with pytest.raises(ValidationError):
        assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=bad, seen=None)
    assert_nothing_written()


def test_a_pathologist_must_be_an_account_not_another_record(supervisor, ready_case, another_case):
    with pytest.raises(ValidationError):
        assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=another_case, seen=None)
    assert_nothing_written()


def test_a_case_may_be_given_as_a_case(supervisor, ready_case, pathologist):
    made = assign_case(actor=supervisor, case_id=ready_case, pathologist=pathologist, seen=None)
    assert made.case_id == ready_case.pk


@pytest.mark.parametrize("bad", [True, "1", 1.0, 0, -1, 2**63])
def test_seen_must_be_none_or_a_real_integer_id(supervisor, ready_case, pathologist, bad):
    with pytest.raises(ValidationError):
        assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=bad)
    with pytest.raises(ValidationError):
        take_case(actor=pathologist, case_id=ready_case.pk, seen=bad)
    assert_nothing_written()


def test_seen_of_the_wrong_model_is_refused(supervisor, ready_case, pathologist):
    for wrong in (ready_case, pathologist):
        with pytest.raises(ValidationError) as caught:
            assign_case(
                actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=wrong
            )
        assert "seen" in caught.value.message_dict
    assert_nothing_written()


def test_seen_may_be_the_assignment_itself(supervisor, ready_case, pathologist, pathologist_two):
    made = first(supervisor, ready_case, pathologist)
    again = assign_case(
        actor=supervisor,
        case_id=ready_case.pk,
        pathologist=pathologist_two.pk,
        seen=made,
        reason="Leave.",
    )
    assert again.replaces_id == made.pk


@pytest.mark.parametrize("bad", [5, 1.5, b"x", ["x"], {"a": 1}, True])
def test_a_reason_must_be_text(supervisor, ready_case, pathologist, pathologist_two, bad):
    made = first(supervisor, ready_case, pathologist)
    with pytest.raises(ValidationError) as caught:
        assign_case(
            actor=supervisor,
            case_id=ready_case.pk,
            pathologist=pathologist_two.pk,
            seen=made.pk,
            reason=bad,
        )
    assert "reason" in caught.value.message_dict
    with pytest.raises(ValidationError):
        take_case(actor=pathologist_two, case_id=ready_case.pk, seen=made.pk, reason=bad)
    assert Assignment.objects.count() == 1


def test_an_unknown_case_is_refused(supervisor, pathologist):
    with pytest.raises(ValidationError):
        assign_case(actor=supervisor, case_id=987654, pathologist=pathologist.pk, seen=None)
    assert_nothing_written()


# --- Audit --------------------------------------------------------------------------------------


def test_each_change_is_audited_once(
    supervisor, pathologist, pathologist_two, ready_case, another_case
):
    one = first(supervisor, ready_case, pathologist)
    two = assign_case(
        actor=supervisor,
        case_id=ready_case.pk,
        pathologist=pathologist_two.pk,
        seen=one.pk,
        reason="On leave; call 555-0100 for Zzcasefamily.",
    )
    three = take_case(actor=pathologist, case_id=another_case.pk, seen=None)
    four = take_case(actor=pathologist, case_id=ready_case.pk, seen=two.pk, reason="Specialty.")
    expected = {
        one: ("case.assigned", supervisor, None),
        two: ("case.reassigned", supervisor, one),
        three: ("case.taken", pathologist, None),
        four: ("case.taken_over", pathologist, two),
    }
    assert events().count() == 4
    for made, (action, actor, before) in expected.items():
        event = events().get(object_id=str(made.pk))
        assert event.action == action and event.actor_id == actor.pk
        assert event.reason == made.reason
        assert event.after == {
            "case": made.case_id,
            "sequence": made.sequence,
            "pathologist": made.pathologist_id,
            "assigned_by": made.assigned_by_id,
            "assigned_at": made.assigned_at.isoformat(),
            "replaces": made.replaces_id,
        }
        if before is None:
            assert event.before == {}
        else:
            assert event.before["pathologist"] == before.pathologist_id
            assert event.before["assigned_at"] == before.assigned_at.isoformat()
            assert event.before["sequence"] == before.sequence
            assert event.before["replaces"] == before.replaces_id
    # The reason is kept as written, so the stored text is exactly what was given.
    assert events().get(object_id=str(two.pk)).reason == "On leave; call 555-0100 for Zzcasefamily."


def test_the_audit_payload_holds_no_patient_details(
    supervisor, pathologist, pathologist_two, ready_case, patient
):
    one = first(supervisor, ready_case, pathologist)
    assign_case(
        actor=supervisor,
        case_id=ready_case.pk,
        pathologist=pathologist_two.pk,
        seen=one.pk,
        reason="Leave.",
    )
    for event in events():
        text = json.dumps([event.before, event.after])
        assert FAMILY_NAME not in text and "Qqcasegiven" not in text
        assert patient.number not in text


def test_a_refused_change_writes_no_event(supervisor, ready_case, pathologist, assigned):
    with pytest.raises(ValidationError):
        assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
    assert events().count() == 1


# --- Open cases only ----------------------------------------------------------------------------


def test_a_case_past_review_is_refused(supervisor, pathologist, ready_case, later_stage):
    refused(
        "past review",
        lambda: assign_case(
            actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None
        ),
    )
    refused("past review", lambda: take_case(actor=pathologist, case_id=ready_case.pk, seen=None))
    assert_nothing_written()


def test_a_case_past_review_leaves_both_lists(supervisor, pathologist, ready_case, another_case):
    from signout.selectors import unassigned_cases, worklist_cases

    first(supervisor, ready_case, pathologist)
    assert worklist_cases(supervisor, pathologist.pk).filter(pk=ready_case.pk).exists()
    assert unassigned_cases(supervisor).filter(pk=another_case.pk).exists()
    saved = list(status.STAGES)
    status.register_stage(
        "signed_out_test3", "Signed out (test)", Q(pk__in=[ready_case.pk, another_case.pk])
    )
    try:
        assert not worklist_cases(supervisor, pathologist.pk).exists()
        assert not unassigned_cases(supervisor).exists()
    finally:
        status.STAGES[:] = saved


def test_a_reassignment_is_refused_once_the_case_is_past_review(
    supervisor, pathologist, pathologist_two, ready_case
):
    one = first(supervisor, ready_case, pathologist)
    saved = list(status.STAGES)
    status.register_stage("signed_out_test2", "Signed out (test)", Q(pk=ready_case.pk))
    try:
        refused(
            "past review",
            lambda: assign_case(
                actor=supervisor,
                case_id=ready_case.pk,
                pathologist=pathologist_two.pk,
                seen=one.pk,
                reason="Leave.",
            ),
        )
    finally:
        status.STAGES[:] = saved
    assert Assignment.objects.count() == 1


def test_a_case_still_in_histology_is_open(supervisor, pathologist, another_case):
    assert first(supervisor, another_case, pathologist).case_id == another_case.pk
