"""The cases next to each finding of the independent review of emergency access (EA-01 to EA-09),
beside the proving tests adopted from it: the same rule asked at every other place it applies.
Synthetic data only."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import PATIENT_CAPABILITY
from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases.models import Part
from cases.services import accession_case
from core.models import AccessKind, AccessRecord
from emergency import access, selectors, services
from emergency.models import EmergencyReview, EmergencyUseEnd, EndCause
from patients.views import DETAIL_COLUMNS

from .conftest import REASONS, name_reveal, shown
from .test_services import _deactivate, _lapse, _remove_direct, _remove_role

EXPLANATION = "The ward called about an urgent finding."


# --- EA-01: only the columns a read needs -------------------------------------------------------


def _patient_columns(capture):
    columns = set()
    for query in capture:
        sql = query["sql"]
        if sql.startswith('SELECT "patients_patient"."id",'):
            columns.update(sql.partition(" FROM ")[0].removeprefix("SELECT ").split(", "))
    return {column.split(".")[-1].strip('"') for column in columns}


@pytest.mark.parametrize("detail", sorted(DETAIL_COLUMNS))
def test_each_patient_reveal_reads_only_its_own_columns(client, make_user, patient, detail):
    from core.patient_information import fields_of
    from patients.models import Patient

    holder = make_user("holder", "client_services", grant=True)
    client.force_login(holder)
    with CaptureQueriesContext(connection) as capture:
        answer = client.post(reverse("patients:reveal", args=[patient.pk, detail]))
    assert answer.status_code == 200
    read = _patient_columns(capture)
    assert read & fields_of(Patient) <= set(DETAIL_COLUMNS[detail])


def test_the_use_list_and_page_read_no_marked_column_of_the_patient_either(
    client, reviewer, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case, over=True)
    client.force_login(reviewer)
    for url in (reverse("emergency:list"), reverse("emergency:use", args=[use.pk])):
        with CaptureQueriesContext(connection) as capture:
            assert client.get(url).status_code == 200
        assert not any('"patients_patient"' in query["sql"] for query in capture), url


# --- EA-02 and EA-06: each decision and each rule at READ COMMITTED only ---------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_the_seed_writers_refuse_a_stale_snapshot(reviewer, user_with_emergency, a_case, level):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            services.seed_demonstration_settings(
                actor=reviewer, minutes=60, notify_roles=["admin"], reasons=REASONS
            )
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            services.seed_demonstration_use(
                person=user_with_emergency,
                reviewer=reviewer,
                case=a_case,
                reason=REASONS[0],
                explanation=EXPLANATION,
                minutes=30,
                started_at=timezone.now() - timedelta(hours=3),
                ended_after=None,
                review=None,
            )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_the_end_and_review_rules_refuse_a_stale_snapshot(
    user_with_emergency, reviewer, a_case, make_use, level
):
    use = make_use(user_with_emergency, a_case)
    over = make_use(user_with_emergency, a_case, over=True)
    statements = (
        (
            "INSERT INTO emergency_emergencyuseend (use_id, ended_at, cause, request_ref) "
            "VALUES (%s, statement_timestamp(), 'person', '')",
            [use.pk],
        ),
        (
            "INSERT INTO emergency_emergencyreview (use_id, reviewed_by_id, reviewer_name, "
            "reviewer_username, reviewer_roles, outcome, note, reviewed_at, is_demonstration, "
            "request_ref) VALUES (%s, %s, 'x', 'x', 'x', 'appropriate', 'x', "
            "statement_timestamp(), false, '')",
            [over.pk, reviewer.pk],
        ),
    )
    for sql, params in statements:
        with pytest.raises(DatabaseError, match="READ COMMITTED"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
                cursor.execute(sql, params)


# --- EA-03: every read a use gives is recorded while the use is held ------------------------


def _recorded_under_the_lock(captured):
    queries = [item["sql"] for item in captured]
    lock_at = next(
        i
        for i, sql in enumerate(queries)
        if "FOR SHARE" in sql and '"emergency_emergencyuse"' in sql
    )
    written = next(
        i for i, sql in enumerate(queries) if sql.startswith('INSERT INTO "core_accessrecord"')
    )
    return written > lock_at and "COMMIT" not in queries[lock_at:written]


@pytest.mark.django_db(transaction=True)
def test_every_kind_of_read_is_recorded_before_the_use_is_let_go(
    client, user_with_emergency, accessioner, accession_args, make_use
):
    args = accession_args()
    args["parts"][0]["container_label"] = "Invented Label Identity"
    case = accession_case(actor=accessioner, files=[inspect_bytes("req.txt", b"scan")], **args)
    use = make_use(user_with_emergency, case)
    part = Part.objects.get(case_id=case.pk)
    file = Attachment.objects.get()
    client.force_login(user_with_emergency)
    for method, url in (
        ("post", reverse("cases:collection-age", args=[case.pk])),
        ("post", reverse("cases:container-label", args=[case.pk, part.pk])),
        ("get", reverse("attachments:download", args=[file.pk])),
    ):
        with CaptureQueriesContext(connection) as captured:
            assert getattr(client, method)(url).status_code == 200, url
        assert _recorded_under_the_lock(captured), url
    assert AccessRecord.objects.filter(emergency_use_id=use.pk).count() == 3


def test_a_read_by_the_capability_is_still_written_with_its_answer(client, make_user, a_case):
    holder = make_user("holder", "client_services", grant=True)
    client.force_login(holder)
    with CaptureQueriesContext(connection) as captured:
        assert client.post(name_reveal(a_case)).status_code == 200
    record = AccessRecord.objects.get(kind=AccessKind.REVEALED)
    assert record.emergency_use_id is None
    assert any(item["sql"].startswith('INSERT INTO "core_accessrecord"') for item in captured)


# --- EA-04: one clock names the start, the end and the review ---------------------------------


def test_a_review_of_a_use_whose_account_lost_its_authority_records_the_end_first(
    user_with_emergency, reviewer, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    _remove_direct(user_with_emergency)
    review = services.record_review(
        actor=reviewer,
        use_id=use.pk,
        outcome="appropriate",
        note="Checked with the ward.",
        shown=shown(use, reviewer),
    )
    ending = EmergencyUseEnd.objects.get(use=use)
    assert ending.cause == EndCause.AUTHORITY
    assert ending.ended_at <= review.reviewed_at


def test_a_start_is_dated_after_its_locks(user_with_emergency, lab_settings, a_case):
    with connection.cursor() as cursor:
        cursor.execute("SELECT transaction_timestamp()")
        began = cursor.fetchone()[0]
    use = services.start(
        actor=user_with_emergency,
        case_id=a_case.pk,
        reason=REASONS[0],
        explanation=EXPLANATION,
        settings_revision=lab_settings.revision,
    )
    assert use.started_at > began
    assert use.ends_at - use.started_at == timedelta(minutes=lab_settings.minutes)


def test_the_database_refuses_a_review_dated_before_the_end_it_reviews(
    user_with_emergency, reviewer, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    services.end(actor=user_with_emergency, use_id=use.pk)
    ending = EmergencyUseEnd.objects.get(use=use)
    with pytest.raises(DatabaseError), transaction.atomic():
        EmergencyReview.objects.create(
            use=use,
            reviewed_by=reviewer,
            reviewer_name="x",
            reviewer_username="x",
            reviewer_roles="x",
            outcome="appropriate",
            note="x",
            reviewed_at=ending.ended_at - timedelta(seconds=1),
        )


def test_the_database_refuses_an_end_or_a_review_dated_ahead_of_the_clock(
    user_with_emergency, reviewer, a_case, make_use
):
    use = make_use(user_with_emergency, a_case, minutes=480)
    later = timezone.now() + timedelta(minutes=30)
    with pytest.raises(DatabaseError), transaction.atomic():
        EmergencyUseEnd.objects.create(use=use, ended_at=later)
    over = make_use(user_with_emergency, a_case, over=True)
    with pytest.raises(DatabaseError), transaction.atomic():
        EmergencyReview.objects.create(
            use=over,
            reviewed_by=reviewer,
            reviewer_name="x",
            reviewer_username="x",
            reviewer_roles="x",
            outcome="appropriate",
            note="x",
            reviewed_at=later,
        )


# --- EA-05: status and controls follow what ends a use -----------------------------------------


@pytest.mark.parametrize("stop", [_remove_direct, _remove_role, _deactivate, _lapse])
def test_the_list_says_awaiting_review_once_authority_is_lost(
    stop, user_with_emergency, reviewer, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    stop(user_with_emergency)
    row = selectors.uses().get(pk=use.pk)
    assert not row.in_force and row.authority_lost
    assert selectors.status_label(row) == "Awaiting review"
    assert (
        not selectors.filtered(selectors.uses(), selectors.Status.IN_FORCE)
        .filter(pk=use.pk)
        .exists()
    )


def test_authority_given_back_before_a_review_gives_again_and_not_after_one(
    user_with_emergency, reviewer, a_case, make_use
):
    from .conftest import emergency_permission

    use = make_use(user_with_emergency, a_case)
    _remove_direct(user_with_emergency)
    user_with_emergency.user_permissions.add(emergency_permission())
    with transaction.atomic():
        assert access.locked_grant(user_with_emergency, a_case.pk) == use
    _remove_direct(user_with_emergency)
    services.record_review(
        actor=reviewer,
        use_id=use.pk,
        outcome="appropriate",
        note="Checked.",
        shown=shown(use, reviewer),
    )
    user_with_emergency.user_permissions.add(emergency_permission())
    with transaction.atomic():
        assert access.locked_grant(user_with_emergency, a_case.pk) is None


def test_the_owner_can_end_a_use_that_gives_nothing_now(
    client, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    _remove_direct(user_with_emergency)
    client.force_login(user_with_emergency)
    page = client.get(reverse("cases:detail", args=[a_case.pk])).content.decode()
    assert reverse("emergency:end", args=[use.pk]) in page
    assert "gives nothing now" in page
    assert client.post(reverse("emergency:end", args=[use.pk])).status_code == 302
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.PERSON


def test_the_owner_with_the_routine_capability_is_told_reads_are_not_marked(
    client, user_with_emergency, a_case, make_use
):
    make_use(user_with_emergency, a_case)
    user_with_emergency.user_permissions.add(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    client.force_login(user_with_emergency)
    page = client.get(reverse("cases:detail", args=[a_case.pk])).content.decode()
    assert "not recorded as emergency access" in page


# --- EA-07: what the pages say about the notice when email is off ------------------------------


def test_security_settings_say_nobody_is_told_when_email_is_off(
    settings, client, reviewer, lab_settings
):
    from jobs.outbox import DUMMY_BACKEND

    settings.EMAIL_BACKEND = DUMMY_BACKEND
    client.force_login(reviewer)
    page = client.get(reverse("security-settings")).content.decode()
    assert "sends no email, so nobody is told" in page


# --- EA-08: a refused submission shows the person's own words ---------------------------------


def test_a_start_sent_while_a_use_started_in_another_tab_keeps_the_words(
    client, user_with_emergency, lab_settings, a_case, make_use
):
    client.force_login(user_with_emergency)
    url = reverse("emergency:start", args=[a_case.pk])
    assert client.get(url).context["form"] is not None
    make_use(user_with_emergency, a_case)
    words = "A second tab: the clinician called again."
    answer = client.post(
        url,
        {"settings_revision": lab_settings.revision, "reason": REASONS[0], "explanation": words},
    )
    assert answer.status_code == 200 and words in answer.content.decode()
    assert "Already in force" in answer.content.decode()


def test_a_start_sent_after_the_routine_capability_was_given_keeps_the_words(
    client, user_with_emergency, lab_settings, a_case
):
    client.force_login(user_with_emergency)
    url = reverse("emergency:start", args=[a_case.pk])
    user_with_emergency.user_permissions.add(
        Permission.objects.get(codename=PATIENT_CAPABILITY, content_type__app_label="accounts")
    )
    words = "Given the routine permission while typing."
    answer = client.post(
        url,
        {"settings_revision": lab_settings.revision, "reason": REASONS[0], "explanation": words},
    )
    assert answer.status_code == 200 and words in answer.content.decode()


def test_a_review_sent_while_the_use_is_still_in_force_keeps_the_note(
    client, reviewer, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case)
    client.force_login(reviewer)
    note = "Reviewed too early, by mistake."
    answer = client.post(
        reverse("emergency:use", args=[use.pk]), {"outcome": "appropriate", "note": note}
    )
    assert answer.status_code == 200 and note in answer.content.decode()
    assert not EmergencyReview.objects.filter(use=use).exists()


def test_a_stale_settings_form_keeps_what_was_typed(client, reviewer, lab_settings):
    client.force_login(reviewer)
    url = reverse("emergency:settings")
    services.save_settings(
        actor=reviewer,
        minutes=45,
        notify_roles=["admin"],
        reasons=REASONS,
        expected_revision=lab_settings.revision,
        reason="Another administrator's change.",
    )
    answer = client.post(
        url,
        {
            "minutes": "50",
            "notify_roles": ["admin"],
            "reasons": "\n".join(REASONS),
            "reason": "Typed while the other change was saved.",
            "expected_revision": lab_settings.revision,
        },
    )
    assert answer.status_code == 200
    assert "Typed while the other change was saved." in answer.content.decode()


# --- EA-09: the history says what each change replaced -----------------------------------------


def test_the_history_names_changed_reasons_and_unchanged_values(client, reviewer, lab_settings):
    services.save_settings(
        actor=reviewer,
        minutes=lab_settings.minutes,
        notify_roles=list(lab_settings.notify_roles),
        reasons=[*REASONS, "A third synthetic reason"],
        expected_revision=lab_settings.revision,
        reason="One more reason.",
    )
    client.force_login(reviewer)
    history = client.get(reverse("security-settings")).context["history"]
    (event,) = [e for e in history if e.action == services.SETTINGS_CHANGED]
    assert "reasons: 3 (was 2, changed)" in event.detail
    assert "(was" not in event.detail.split("reasons:")[0]


def test_a_settings_save_with_nothing_changed_is_still_refused(reviewer, lab_settings):
    with pytest.raises(ValidationError):
        services.save_settings(
            actor=reviewer,
            minutes=lab_settings.minutes,
            notify_roles=list(lab_settings.notify_roles),
            reasons=list(lab_settings.reasons),
            expected_revision=lab_settings.revision,
            reason="Nothing new.",
        )
