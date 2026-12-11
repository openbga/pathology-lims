"""The services of emergency access, called directly: start, the notices it records, end, review,
the laboratory's settings, and what lets a person reveal (emergency.access). Synthetic data only."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import roles_and_capabilities
from cases.models import Case
from core.models import AuditEvent
from emergency import access, notices, services
from emergency.models import (
    MAX_MINUTES,
    MAX_REASONS,
    MIN_MINUTES,
    REASON_MAX,
    EmergencyReview,
    EmergencySettings,
    EmergencyUse,
    EmergencyUseEnd,
)
from jobs.models import Notice
from patients.permissions import reading_may_see

from .conftest import REASONS, emergency_permission, shown

EXPLANATION = "The ward called about an urgent finding; the usual holder is away."
# The invented patient of the case fixtures (cases/tests/conftest.py).
PATIENT_TEXT = ("Zzcasefamily", "Qqcasegiven", "1970-03-15", "15 March 1970", "1970")


def fresh(user):
    """The account read again, as a change reads it (no permission cache on the instance)."""
    return User.objects.get(pk=user.pk)


def begin(user, case, **changes):
    arguments = {
        "actor": user,
        "case_id": case.pk,
        "reason": REASONS[0],
        "explanation": EXPLANATION,
        "settings_revision": 1,
    }
    arguments.update(changes)
    return services.start(**arguments)


def message_of(error):
    return " ".join(error.value.messages)


# Starting: who may ------------------------------------------------------------------------------


def test_a_holder_of_the_capability_with_a_role_starts(user_with_emergency, lab_settings, a_case):
    use = begin(user_with_emergency, a_case)
    assert use.case_id == a_case.pk and use.user_id == user_with_emergency.pk
    assert use.reason == REASONS[0] and use.explanation == EXPLANATION and use.minutes == 30
    assert use.ends_at - use.started_at == timedelta(minutes=30)
    assert use.user_username == "night-histo"


def test_the_capability_through_a_role_group_is_enough(
    make_user, grant_emergency, lab_settings, a_case
):
    user = make_user("group-holder", "histotechnologist")
    grant_emergency(group="histotechnologist")
    assert begin(user, a_case).user_id == user.pk


def _plain(make_user, grant_emergency):
    return make_user("plain", "histotechnologist")


def _no_role(make_user, grant_emergency):
    return grant_emergency(make_user("norole"))


def _inactive(make_user, grant_emergency):
    user = grant_emergency(make_user("inactive", "histotechnologist"))
    user.is_active = False
    user.save()
    return user


def _portal(make_user, grant_emergency, clinic=None):
    return grant_emergency(make_user("portal", client=clinic))


def _superuser(make_user, grant_emergency):
    return make_user("root", is_superuser=True, is_staff=True)


def _grant_ended(make_user, grant_emergency):
    user = grant_emergency(make_user("lapsed", "histotechnologist"))
    CapabilityEnd.objects.create(
        user=user, permission=emergency_permission(), ends_at=timezone.now() - timedelta(days=1)
    )
    return user


@pytest.mark.parametrize(
    "build",
    [_plain, _no_role, _inactive, _superuser, _grant_ended],
    ids=["no-capability", "no-role", "inactive", "superuser", "grant-ended"],
)
def test_who_may_not_start(make_user, grant_emergency, lab_settings, a_case, build):
    user = build(make_user, grant_emergency)
    with pytest.raises(PermissionDenied):
        begin(user, a_case)
    assert not EmergencyUse.objects.exists()
    assert not AuditEvent.objects.filter(action=services.STARTED).exists()


def test_a_client_portal_account_may_not_start(
    make_user, grant_emergency, clinic, lab_settings, a_case
):
    user = _portal(make_user, grant_emergency, clinic)
    with pytest.raises(PermissionDenied):
        begin(user, a_case)
    assert not EmergencyUse.objects.exists()


# Starting: what is refused ----------------------------------------------------------------------


def test_a_holder_of_patient_information_needs_none(
    make_user, grant_emergency, lab_settings, a_case
):
    user = grant_emergency(make_user("both", "histotechnologist", grant=True))
    with pytest.raises(ValidationError) as error:
        begin(user, a_case)
    assert message_of(error) == services.ALREADY_HOLDS
    assert not EmergencyUse.objects.exists()


def test_settings_never_saved(user_with_emergency, a_case):
    with pytest.raises(ValidationError) as error:
        begin(user_with_emergency, a_case, settings_revision=0)
    assert message_of(error) == services.NOT_SET_UP


def test_settings_without_a_time_limit(user_with_emergency, lab_settings, a_case):
    EmergencySettings.objects.filter(pk=1).update(minutes=None)
    with pytest.raises(ValidationError) as error:
        begin(user_with_emergency, a_case)
    assert message_of(error) == services.NOT_SET_UP


def test_a_stale_settings_revision(user_with_emergency, lab_settings, a_case):
    with pytest.raises(ValidationError) as error:
        begin(user_with_emergency, a_case, settings_revision=0)
    assert message_of(error) == services.SETTINGS_CHANGED_SINCE
    EmergencySettings.objects.filter(pk=1).update(revision=2)
    with pytest.raises(ValidationError) as error:
        begin(user_with_emergency, a_case, settings_revision=1)
    assert message_of(error) == services.SETTINGS_CHANGED_SINCE
    assert not EmergencyUse.objects.exists()


@pytest.mark.parametrize("revision", [True, -1, "1", None])
def test_a_revision_that_is_not_a_whole_number(user_with_emergency, lab_settings, a_case, revision):
    with pytest.raises(ValidationError):
        begin(user_with_emergency, a_case, settings_revision=revision)


@pytest.mark.parametrize("reason", ["Because", "", None, REASONS[0].lower(), 3, ["x"]])
def test_a_reason_not_on_the_list(user_with_emergency, lab_settings, a_case, reason):
    with pytest.raises(ValidationError) as error:
        begin(user_with_emergency, a_case, reason=reason)
    assert error.value.message_dict == {"reason": [services.REASON_REQUIRED]}


@pytest.mark.parametrize("explanation", ["", "   \n\t ", None])
def test_an_empty_explanation(user_with_emergency, lab_settings, a_case, explanation):
    with pytest.raises(ValidationError) as error:
        begin(user_with_emergency, a_case, explanation=explanation)
    assert error.value.message_dict == {"explanation": [services.EXPLANATION_REQUIRED]}


def test_an_explanation_over_the_limit(user_with_emergency, lab_settings, a_case):
    with pytest.raises(ValidationError) as error:
        begin(user_with_emergency, a_case, explanation="x" * (services.EXPLANATION_LIMIT + 1))
    assert "explanation" in error.value.message_dict
    use = begin(user_with_emergency, a_case, explanation="x" * services.EXPLANATION_LIMIT)
    assert len(use.explanation) == services.EXPLANATION_LIMIT


@pytest.mark.parametrize("case_id", ["1", None, True, 1.0, 0, 987654321])
def test_a_case_that_is_not_one(user_with_emergency, lab_settings, a_case, case_id):
    with pytest.raises(Case.DoesNotExist):
        services.start(
            actor=user_with_emergency,
            case_id=case_id,
            reason=REASONS[0],
            explanation=EXPLANATION,
            settings_revision=1,
        )
    assert not EmergencyUse.objects.exists()


def test_the_case_is_checked_after_the_settings(user_with_emergency, lab_settings, a_case):
    # A missing case never leaves a use or an event behind.
    with pytest.raises(Case.DoesNotExist):
        services.start(
            actor=user_with_emergency,
            case_id=987654321,
            reason=REASONS[0],
            explanation=EXPLANATION,
            settings_revision=1,
        )
    assert not AuditEvent.objects.filter(action=services.STARTED).exists()
    assert not Notice.objects.exists()


# Starting: one use in force for a person and a case ---------------------------------------------


def test_a_second_start_on_the_same_case_while_in_force(user_with_emergency, lab_settings, a_case):
    first = begin(user_with_emergency, a_case)
    with pytest.raises(services.AlreadyInForce) as error:
        begin(user_with_emergency, a_case)
    assert error.value.use.pk == first.pk
    assert EmergencyUse.objects.count() == 1


def test_a_start_again_after_the_person_ended_the_first(user_with_emergency, lab_settings, a_case):
    first = begin(user_with_emergency, a_case)
    services.end(actor=user_with_emergency, use_id=first.pk)
    second = begin(user_with_emergency, a_case)
    assert second.pk != first.pk and EmergencyUse.objects.count() == 2


def test_a_start_again_after_the_time_limit(user_with_emergency, lab_settings, a_case, make_use):
    make_use(user_with_emergency, a_case, over=True)
    assert begin(user_with_emergency, a_case).pk


def test_a_start_on_another_case_is_a_separate_use(
    user_with_emergency, lab_settings, a_case, other_case
):
    first = begin(user_with_emergency, a_case)
    second = begin(user_with_emergency, other_case)
    assert first.pk != second.pk and second.case_id == other_case.pk


def test_another_person_may_use_it_on_the_same_case(
    make_user, grant_emergency, user_with_emergency, lab_settings, a_case
):
    other = grant_emergency(make_user("night-cyto", "cytotechnologist"))
    begin(user_with_emergency, a_case)
    assert begin(other, a_case).user_id == other.pk


# Starting: the audit event ----------------------------------------------------------------------


def test_the_started_event_holds_the_use_and_nothing_of_the_patient(
    user_with_emergency, lab_settings, a_case
):
    use = begin(user_with_emergency, a_case)
    event = AuditEvent.objects.get(action=services.STARTED)
    assert event.actor_id == user_with_emergency.pk
    assert event.object_type == "emergency.emergencyuse" and event.object_id == str(use.pk)
    assert event.after == {
        "case": a_case.pk,
        "case_number": Case.objects.get(pk=a_case.pk).number,
        "reason": REASONS[0],
        "minutes": 30,
        "started_at": use.started_at.isoformat(),
        "ends_at": use.ends_at.isoformat(),
    }
    assert event.reason == EXPLANATION
    text = f"{event.before} {event.after} {event.reason}"
    for fragment in PATIENT_TEXT:
        assert fragment not in text


def test_the_explanation_is_audited_as_written_but_trimmed_of_its_edges(
    user_with_emergency, lab_settings, a_case
):
    begin(user_with_emergency, a_case, explanation="  Called by <the ward>.  ")
    assert AuditEvent.objects.get(action=services.STARTED).reason == "Called by <the ward>."


# Notices (the case fixtures' own supervisor, "super", is a supervisor too) ----------------------


@pytest.fixture
def staff(make_user):
    """Accounts to be told, or not."""
    admin = make_user("lab-admin", "admin")
    other_admin = make_user("lab-admin-two", "admin")
    supervisor = make_user("lab-super", "supervisor")
    pathologist = make_user("lab-patho", "pathologist")
    return {
        "admin": admin,
        "other_admin": other_admin,
        "supervisor": supervisor,
        "pathologist": pathologist,
    }


def told_usernames():
    return set(Notice.objects.values_list("recipient__username", flat=True))


def tell(*roles):
    EmergencySettings.objects.filter(pk=1).update(notify_roles=list(roles))


def test_the_chosen_roles_are_told_in_the_start_transaction(
    user_with_emergency, lab_settings, a_case, staff
):
    tell("admin", "supervisor")
    use = begin(user_with_emergency, a_case)
    assert told_usernames() == {"lab-admin", "lab-admin-two", "lab-super", "super"}
    notice = Notice.objects.get(recipient=staff["admin"])
    assert notice.topic == notices.TOPIC and notice.object_id == use.pk
    assert notice.reference == Case.objects.get(pk=a_case.pk).number
    assert notice.events == [notices.EVENT] and notice.data == {"use": use.pk}


def test_nothing_is_recorded_when_the_start_is_refused(
    user_with_emergency, lab_settings, a_case, staff
):
    with pytest.raises(ValidationError):
        begin(user_with_emergency, a_case, explanation="")
    assert not Notice.objects.exists()


def test_a_role_not_chosen_is_not_told(user_with_emergency, lab_settings, a_case, staff, make_user):
    # Choosing the supervisor role does not tell an account that holds only the admin role.
    tell("supervisor")
    begin(user_with_emergency, a_case)
    assert told_usernames() == {"lab-super", "super"}


def test_the_person_who_started_it_is_not_told_even_with_a_chosen_role(
    make_user, grant_emergency, lab_settings, a_case, staff
):
    starter = grant_emergency(make_user("night-admin", "admin"))
    tell("admin")
    begin(starter, a_case)
    assert told_usernames() == {"lab-admin", "lab-admin-two"}


def test_inactive_and_addressless_and_portal_accounts_are_not_told(
    user_with_emergency, lab_settings, a_case, staff, make_user, clinic
):
    tell("supervisor")
    gone = make_user("gone-super", "supervisor")
    gone.is_active = False
    gone.save()
    nameless = make_user("nameless-super", "supervisor")
    User.objects.filter(pk=nameless.pk).update(email="")
    portal = make_user("portal-super", "supervisor", client=clinic)
    assert portal.client_id is not None
    begin(user_with_emergency, a_case)
    assert told_usernames() == {"lab-super", "super"}


def test_nobody_is_told_when_no_account_holds_a_chosen_role(
    user_with_emergency, lab_settings, a_case
):
    tell("billing")
    begin(user_with_emergency, a_case)
    assert not Notice.objects.exists()


@pytest.fixture
def told_notices(user_with_emergency, lab_settings, a_case, staff):
    """The notices of one start, by recipient username; the admin role and the supervisor role are
    told."""
    tell("admin", "supervisor")
    begin(user_with_emergency, a_case)
    return {
        notice.recipient.username: notice for notice in Notice.objects.select_related("recipient")
    }


def test_a_notice_names_the_case_and_nothing_else(told_notices, a_case, user_with_emergency):
    number = Case.objects.get(pk=a_case.pk).number
    for notice in told_notices.values():
        prepared = notices.prepare(notice)
        assert prepared is not None and prepared.event == notices.EVENT
        text = f"{prepared.subject}\n{prepared.body}"
        assert number in prepared.subject and number in prepared.body
        for hidden in (
            *PATIENT_TEXT,
            EXPLANATION,
            REASONS[0],
            user_with_emergency.username,
            user_with_emergency.get_username(),
        ):
            assert hidden not in text


def test_the_link_is_the_use_page_for_an_administrator_and_the_case_for_others(
    told_notices, a_case
):
    from django.urls import reverse

    use = EmergencyUse.objects.get()
    admin = notices.prepare(told_notices["lab-admin"])
    assert admin.to == "lab-admin@example.invalid"
    assert f"next={reverse('emergency:use', args=[use.pk])}" in admin.body
    supervisor = notices.prepare(told_notices["lab-super"])
    assert f"next={reverse('cases:detail', args=[a_case.pk])}" in supervisor.body
    assert "/emergency/" not in supervisor.body


def test_a_notice_no_longer_applies_to_a_deactivated_recipient(told_notices, staff):
    recipient = staff["supervisor"]
    recipient.is_active = False
    recipient.save()
    assert notices.prepare(told_notices["lab-super"]) is None


def test_a_notice_no_longer_applies_when_the_recipient_lost_the_role(told_notices, staff):
    staff["supervisor"].groups.remove(Group.objects.get(name="supervisor"))
    assert notices.prepare(told_notices["lab-super"]) is None


def test_a_notice_no_longer_applies_when_the_settings_stop_telling_the_role(told_notices):
    tell("admin")
    assert notices.prepare(told_notices["lab-super"]) is None
    assert notices.prepare(told_notices["lab-admin"]) is not None


def test_a_notice_no_longer_applies_without_settings(told_notices):
    EmergencySettings.objects.all().delete()
    assert notices.prepare(told_notices["lab-admin"]) is None


# Ending -----------------------------------------------------------------------------------------


def test_the_person_ends_their_use(user_with_emergency, lab_settings, a_case):
    use = begin(user_with_emergency, a_case)
    ending = services.end(actor=user_with_emergency, use_id=use.pk)
    assert EmergencyUseEnd.objects.get(use=use).pk == ending.pk
    event = AuditEvent.objects.get(action=services.ENDED)
    assert event.actor_id == user_with_emergency.pk and event.object_id == str(use.pk)
    assert event.after == {"ended_at": ending.ended_at.isoformat(), "case": a_case.pk}
    with transaction.atomic():
        assert access.locked_grant(fresh(user_with_emergency), a_case.pk) is None


def test_another_person_may_not_end_it(
    make_user, grant_emergency, user_with_emergency, reviewer, lab_settings, a_case
):
    use = begin(user_with_emergency, a_case)
    other = grant_emergency(make_user("night-cyto", "cytotechnologist"))
    for person in (other, reviewer):
        with pytest.raises(PermissionDenied):
            services.end(actor=person, use_id=use.pk)
    assert not EmergencyUseEnd.objects.exists()


def test_a_use_ended_already(user_with_emergency, lab_settings, a_case):
    use = begin(user_with_emergency, a_case)
    services.end(actor=user_with_emergency, use_id=use.pk)
    with pytest.raises(ValidationError) as error:
        services.end(actor=user_with_emergency, use_id=use.pk)
    assert message_of(error) == services.ALREADY_ENDED
    assert EmergencyUseEnd.objects.count() == 1


def test_ending_a_use_past_its_time_limit(user_with_emergency, lab_settings, a_case, make_use):
    use = make_use(user_with_emergency, a_case, over=True)
    with pytest.raises(ValidationError) as error:
        services.end(actor=user_with_emergency, use_id=use.pk)
    assert message_of(error) == services.ALREADY_ENDED
    assert not EmergencyUseEnd.objects.exists()


@pytest.mark.parametrize("use_id", [987654321, True, "1", None])
def test_ending_a_use_that_is_not_there(user_with_emergency, use_id):
    with pytest.raises(EmergencyUse.DoesNotExist):
        services.end(actor=user_with_emergency, use_id=use_id)


def test_an_inactive_account_may_not_end_it(user_with_emergency, lab_settings, a_case, make_use):
    use = make_use(user_with_emergency, a_case)
    user_with_emergency.is_active = False
    user_with_emergency.save()
    with pytest.raises(PermissionDenied):
        services.end(actor=user_with_emergency, use_id=use.pk)


# Reviewing --------------------------------------------------------------------------------------


@pytest.fixture
def over_use(user_with_emergency, lab_settings, a_case, make_use):
    return make_use(user_with_emergency, a_case, over=True)


def review(person, use, **changes):
    arguments = {
        "actor": person,
        "use_id": use.pk,
        "outcome": "appropriate",
        "note": "Asked the ward; the reason held.",
        "shown": shown(use, person),
    }
    arguments.update(changes)
    return services.record_review(**arguments)


def test_the_administrator_reviews_an_ended_use(reviewer, over_use):
    recorded = review(reviewer, over_use)
    assert EmergencyReview.objects.get(use=over_use).pk == recorded.pk
    assert recorded.reviewed_by_id == reviewer.pk and recorded.reviewer_username == "lab-admin"
    event = AuditEvent.objects.get(action=services.REVIEWED)
    assert event.actor_id == reviewer.pk and event.object_id == str(over_use.pk)
    assert event.after == {
        "outcome": "appropriate",
        "note": "Asked the ward; the reason held.",
        "reviewed_at": recorded.reviewed_at.isoformat(),
    }


def test_a_use_the_person_ended_is_reviewed(user_with_emergency, reviewer, lab_settings, a_case):
    use = begin(user_with_emergency, a_case)
    services.end(actor=user_with_emergency, use_id=use.pk)
    assert review(reviewer, use, outcome="not_appropriate").outcome == "not_appropriate"


def test_the_note_is_audited_as_written(reviewer, over_use):
    review(reviewer, over_use, note="  Whom I asked <b>and</b> what.  ")
    assert AuditEvent.objects.get(action=services.REVIEWED).after["note"] == (
        "Whom I asked <b>and</b> what."
    )


@pytest.mark.parametrize("role", ["supervisor", "pathologist", "billing", None])
def test_only_the_administrator_role_reviews(make_user, over_use, role):
    person = make_user("not-admin", *([role] if role else []))
    with pytest.raises(PermissionDenied):
        review(person, over_use)
    assert not EmergencyReview.objects.exists()


def test_a_portal_account_may_not_review(make_user, clinic, over_use):
    with pytest.raises(PermissionDenied):
        review(make_user("portal", client=clinic), over_use)


def test_never_the_persons_own_use_even_for_an_administrator(
    make_user, grant_emergency, lab_settings, a_case, make_use
):
    person = grant_emergency(make_user("night-admin", "admin"))
    use = make_use(person, a_case, over=True)
    with pytest.raises(ValidationError) as error:
        review(person, use)
    assert message_of(error) == services.OWN_USE
    assert not EmergencyReview.objects.exists()


def test_not_while_in_force(user_with_emergency, reviewer, lab_settings, a_case):
    use = begin(user_with_emergency, a_case)
    with pytest.raises(ValidationError) as error:
        review(reviewer, use)
    assert message_of(error) == services.STILL_IN_FORCE


def test_not_twice(make_user, reviewer, over_use):
    review(reviewer, over_use)
    with pytest.raises(ValidationError) as error:
        review(make_user("lab-admin-two", "admin"), over_use)
    assert message_of(error) == services.ALREADY_REVIEWED
    assert EmergencyReview.objects.count() == 1


@pytest.mark.parametrize("outcome", ["", None, "Appropriate", "fine", 1])
def test_the_outcome_must_be_one_offered(reviewer, over_use, outcome):
    with pytest.raises(ValidationError) as error:
        review(reviewer, over_use, outcome=outcome)
    assert error.value.message_dict == {"outcome": [services.OUTCOME_REQUIRED]}


@pytest.mark.parametrize("note", ["", "  \n ", None])
def test_the_note_is_required(reviewer, over_use, note):
    with pytest.raises(ValidationError) as error:
        review(reviewer, over_use, note=note)
    assert error.value.message_dict == {"note": [services.NOTE_REQUIRED]}


def test_the_note_has_a_limit(reviewer, over_use):
    with pytest.raises(ValidationError) as error:
        review(reviewer, over_use, note="n" * (services.NOTE_LIMIT + 1))
    assert "note" in error.value.message_dict
    assert len(review(reviewer, over_use, note="n" * services.NOTE_LIMIT).note) == 2000


@pytest.mark.parametrize("use_id", [True, "1", None])
def test_reviewing_a_use_that_is_not_there(reviewer, use_id):
    with pytest.raises(EmergencyUse.DoesNotExist):
        services.record_review(
            actor=reviewer, use_id=use_id, outcome="appropriate", note="Seen.", shown=""
        )


def test_reviewing_a_use_id_that_is_not_there(reviewer):
    from django.core import signing

    # The evidence is verified first: none was issued for it, so it is refused as changed.
    with pytest.raises(ValidationError) as refused:
        services.record_review(
            actor=reviewer, use_id=987654321, outcome="appropriate", note="Seen.", shown=""
        )
    assert refused.value.error_list[0].code == "changed"
    # Evidence for that id and this reviewer (as for a use deleted meanwhile): no such use.
    claim = {"use": 987654321, "reviewer": reviewer.pk, "reads": "", "end": "limit"}
    with pytest.raises(EmergencyUse.DoesNotExist):
        services.record_review(
            actor=reviewer,
            use_id=987654321,
            outcome="appropriate",
            note="Seen.",
            shown=signing.dumps(claim, salt=services.EVIDENCE_SALT),
        )


# The laboratory's settings ----------------------------------------------------------------------


def save(actor, **changes):
    arguments = {
        "actor": actor,
        "minutes": 30,
        "notify_roles": ["admin"],
        "reasons": list(REASONS),
        "expected_revision": 0,
        "reason": "Set up emergency access.",
    }
    arguments.update(changes)
    return services.save_settings(**arguments)


def test_the_first_save_writes_the_row(reviewer, db):
    row = save(reviewer, notify_roles=["supervisor", "admin"])
    assert row.pk == 1 and row.revision == 1 and row.minutes == 30
    assert row.notify_roles == ["admin", "supervisor"]  # in the order of the roles
    assert row.reasons == REASONS and not row.is_demonstration
    event = AuditEvent.objects.get(action=services.SETTINGS_CHANGED)
    assert event.actor_id == reviewer.pk
    assert event.before == {
        "minutes": None,
        "notify_roles": [],
        "reasons": [],
        "demonstration": False,
    }
    assert event.after == {
        "minutes": 30,
        "notify_roles": ["admin", "supervisor"],
        "reasons": REASONS,
        "demonstration": False,
    }
    assert event.reason == "Set up emergency access."


def test_a_later_save_raises_the_revision_and_audits_before_and_after(reviewer, lab_settings):
    row = save(reviewer, minutes=45, expected_revision=1, reason="Longer shifts.")
    assert row.revision == 2 and row.minutes == 45
    event = AuditEvent.objects.get(action=services.SETTINGS_CHANGED)
    assert event.before["minutes"] == 30 and event.after["minutes"] == 45
    assert event.reason == "Longer shifts."


@pytest.mark.parametrize("role", ["supervisor", "pathologist", None])
def test_only_the_administrator_saves(make_user, lab_settings, role):
    person = make_user("not-admin", *([role] if role else []))
    with pytest.raises(PermissionDenied):
        save(person, minutes=45, expected_revision=1)
    assert EmergencySettings.objects.get().minutes == 30


@pytest.mark.parametrize("minutes", [MIN_MINUTES - 1, MAX_MINUTES + 1, 0, -5, True, "30", 30.0])
def test_minutes_out_of_bounds(reviewer, db, minutes):
    with pytest.raises(ValidationError) as error:
        save(reviewer, minutes=minutes)
    assert error.value.message_dict == {"minutes": [services.MINUTES_RANGE]}


@pytest.mark.parametrize("minutes", [MIN_MINUTES, MAX_MINUTES, 60])
def test_minutes_within_bounds(reviewer, db, minutes):
    assert save(reviewer, minutes=minutes).minutes == minutes


def test_no_time_limit_may_be_saved_with_nothing_else(reviewer, lab_settings):
    row = save(reviewer, minutes=None, notify_roles=[], reasons=[], expected_revision=1)
    assert row.minutes is None
    assert not access.is_set_up(row)


def test_a_time_limit_needs_a_role_and_a_reason(reviewer, db):
    with pytest.raises(ValidationError) as error:
        save(reviewer, notify_roles=[])
    assert error.value.message_dict == {"notify_roles": [services.ROLES_REQUIRED]}
    with pytest.raises(ValidationError) as error:
        save(reviewer, reasons=[" ", ""])
    assert error.value.message_dict == {"reasons": [services.REASONS_REQUIRED]}


def test_reasons_are_trimmed_and_blank_lines_dropped(reviewer, db):
    row = save(reviewer, reasons=["  First reason  ", "", "   ", "Second reason"])
    assert row.reasons == ["First reason", "Second reason"]


def test_a_reason_twice_in_any_letter_case_is_refused(reviewer, db):
    with pytest.raises(ValidationError) as error:
        save(reviewer, reasons=["Urgent finding", "  urgent FINDING "])
    assert error.value.message_dict == {"reasons": ["Give each reason once."]}


def test_at_most_twelve_reasons(reviewer, db):
    many = [f"Reason {number}" for number in range(MAX_REASONS + 1)]
    with pytest.raises(ValidationError):
        save(reviewer, reasons=many)
    assert len(save(reviewer, reasons=many[:MAX_REASONS]).reasons) == MAX_REASONS


def test_a_reason_has_a_length_limit(reviewer, db):
    with pytest.raises(ValidationError):
        save(reviewer, reasons=["r" * (REASON_MAX + 1)])
    assert save(reviewer, reasons=["r" * REASON_MAX]).reasons == ["r" * REASON_MAX]


@pytest.mark.parametrize("roles", [["janitor"], ["admin", "owner"], "admin", None, [1]])
def test_an_unknown_role_is_refused(reviewer, db, roles):
    with pytest.raises(ValidationError) as error:
        save(reviewer, notify_roles=roles)
    assert "notify_roles" in error.value.message_dict


def test_reasons_must_be_a_list_of_text(reviewer, db):
    for bad in ("one reason", None, [3]):
        with pytest.raises(ValidationError) as error:
            save(reviewer, reasons=bad)
        assert "reasons" in error.value.message_dict


def test_the_reason_for_the_change_is_required(reviewer, db):
    for bad in ("", "  ", None):
        with pytest.raises(ValidationError) as error:
            save(reviewer, reason=bad)
        assert "reason" in error.value.message_dict
    with pytest.raises(ValidationError):
        save(reviewer, reason="r" * (services.REASON_LIMIT + 1))


def test_a_stale_revision_is_refused(reviewer, lab_settings):
    with pytest.raises(ValidationError) as error:
        save(reviewer, minutes=45, expected_revision=0)
    assert message_of(error) == services.SETTINGS_STALE
    with pytest.raises(ValidationError):
        save(reviewer, minutes=45, expected_revision=2)
    assert EmergencySettings.objects.get().minutes == 30
    assert not AuditEvent.objects.filter(action=services.SETTINGS_CHANGED).exists()


@pytest.mark.parametrize("revision", [True, -1, "1", None])
def test_a_revision_that_is_not_a_whole_number_is_refused(reviewer, lab_settings, revision):
    with pytest.raises(ValidationError):
        save(reviewer, minutes=45, expected_revision=revision)


def test_a_save_equal_to_what_is_stored_is_refused(reviewer, lab_settings):
    with pytest.raises(ValidationError) as error:
        save(reviewer, expected_revision=1, notify_roles=["admin"], reasons=list(REASONS))
    assert message_of(error) == services.NOTHING_CHANGED
    assert EmergencySettings.objects.get().revision == 1
    assert not AuditEvent.objects.filter(action=services.SETTINGS_CHANGED).exists()


def test_the_first_save_equal_to_nothing_is_refused(reviewer, db):
    with pytest.raises(ValidationError) as error:
        save(reviewer, minutes=None, notify_roles=[], reasons=[])
    assert message_of(error) == services.NOTHING_CHANGED
    assert not EmergencySettings.objects.exists()


def test_saving_the_demonstration_values_as_they_read_makes_them_the_laboratorys(
    reviewer, lab_settings
):
    EmergencySettings.objects.filter(pk=1).update(is_demonstration=True)
    row = save(reviewer, expected_revision=1)
    assert not row.is_demonstration and row.revision == 2
    event = AuditEvent.objects.get(action=services.SETTINGS_CHANGED)
    # The values stay; the record says they stopped being demonstration values (review EA-09).
    assert event.before.pop("demonstration") is True
    assert event.after.pop("demonstration") is False
    assert event.before == event.after
    with pytest.raises(ValidationError) as error:
        save(reviewer, expected_revision=2)
    assert message_of(error) == services.NOTHING_CHANGED


def test_a_change_leaves_a_use_in_force_as_it_was_given(
    reviewer, user_with_emergency, lab_settings, a_case
):
    use = begin(user_with_emergency, a_case)
    save(reviewer, minutes=5, expected_revision=1)
    kept = EmergencyUse.objects.get(pk=use.pk)
    assert kept.minutes == 30 and kept.ends_at == use.ends_at and kept.reason == use.reason


# What lets a person reveal ----------------------------------------------------------------------


def page(user, case):
    roles, capabilities = roles_and_capabilities(user)
    return access.page_grant(
        user,
        case.pk,
        viewer=reading_may_see(roles, capabilities),
        roles=roles,
        capabilities=capabilities,
    )


def grants(user, case):
    """(the page's grant, the reveal's grant) for the account as it now stands."""
    user = fresh(user)
    with transaction.atomic():
        locked = access.locked_grant(user, case.pk)
    return page(user, case), locked


def test_the_capability_is_the_grant_of_a_holder(make_user, a_case):
    holder = make_user("holder", "histotechnologist", grant=True)
    assert grants(holder, a_case) == (access.BY_CAPABILITY, access.BY_CAPABILITY)


def test_the_use_is_the_grant_of_an_eligible_person_on_its_case(
    user_with_emergency, a_case, other_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    page_grant, locked_grant = grants(user_with_emergency, a_case)
    assert page_grant.pk == use.pk and locked_grant.pk == use.pk
    assert access.use_id(locked_grant) == use.pk
    assert grants(user_with_emergency, other_case) == (None, None)


def test_without_a_use_there_is_no_grant(user_with_emergency, a_case):
    assert grants(user_with_emergency, a_case) == (None, None)


def test_another_persons_use_gives_nothing(
    make_user, user_with_emergency, grant_emergency, a_case, make_use
):
    other = grant_emergency(make_user("night-cyto", "cytotechnologist"))
    make_use(other, a_case)
    assert grants(user_with_emergency, a_case) == (None, None)


def test_the_time_limit_ends_the_grant(user_with_emergency, a_case, make_use):
    make_use(user_with_emergency, a_case, over=True)
    assert grants(user_with_emergency, a_case) == (None, None)


def test_a_use_not_yet_started_gives_nothing(user_with_emergency, a_case, make_use):
    make_use(user_with_emergency, a_case, started_ago=-timedelta(hours=1))
    assert grants(user_with_emergency, a_case) == (None, None)


def test_the_persons_end_ends_the_grant(user_with_emergency, a_case, make_use):
    use = make_use(user_with_emergency, a_case)
    assert grants(user_with_emergency, a_case)[1].pk == use.pk
    services.end(actor=user_with_emergency, use_id=use.pk)
    assert grants(user_with_emergency, a_case) == (None, None)


def _remove_direct(user):
    user.user_permissions.remove(emergency_permission())


def _remove_group(user):
    Group.objects.get(name="histotechnologist").permissions.remove(emergency_permission())


def _remove_role(user):
    user.groups.clear()


def _deactivate(user):
    user.is_active = False
    user.save()


def _lapse(user):
    CapabilityEnd.objects.create(
        user=user, permission=emergency_permission(), ends_at=timezone.now() - timedelta(minutes=1)
    )


@pytest.mark.parametrize(
    "undo",
    [_remove_direct, _remove_role, _deactivate, _lapse],
    ids=["capability-removed", "role-removed", "deactivated", "last-day-passed"],
)
def test_a_use_gives_nothing_once_the_person_may_no_longer_use_it(
    user_with_emergency, a_case, make_use, undo
):
    make_use(user_with_emergency, a_case)
    assert grants(user_with_emergency, a_case)[1] is not None
    undo(user_with_emergency)
    assert grants(user_with_emergency, a_case) == (None, None)


def test_removing_the_capability_from_the_role_group_stops_the_use(
    make_user, grant_emergency, a_case, make_use
):
    user = make_user("group-holder", "histotechnologist")
    grant_emergency(group="histotechnologist")
    make_use(user, a_case)
    assert grants(user, a_case)[1] is not None
    _remove_group(user)
    assert grants(user, a_case) == (None, None)


def test_a_portal_account_gets_nothing_from_a_use(make_user, clinic, a_case, make_use):
    portal = make_user("portal", client=clinic)
    make_use(portal, a_case)
    assert grants(portal, a_case) == (None, None)


def test_no_actor_or_no_case_gives_nothing(user_with_emergency, a_case):
    with transaction.atomic():
        assert access.locked_grant(None, a_case.pk) is None
        assert access.locked_grant(user_with_emergency, None) is None
