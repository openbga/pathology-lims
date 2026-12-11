"""Emergency access and the case's own corrections (cases.corrections): moving a case to another
patient or cancelling it ends every use in force on it, recorded with that cause in the change's
transaction, after the use's lock; a cancelled case gives nothing through a use and none starts on
it, while holders of Can view patient information keep its page's reveals. Synthetic data only."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from queue import Queue

import pytest
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import Client
from django.urls import reverse

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases import corrections
from cases.models import Case, Part
from cases.services import accession_case
from cases.tests import issued
from core import access as records
from core.models import AccessRecord, AuditEvent
from emergency import access as grants
from emergency import selectors, services
from emergency.models import EmergencyUseEnd, EndCause
from emergency.tests.conftest import name_reveal, shown
from patients.models import Patient
from patients.services import create_patient

REASON = "Accessioned against the wrong invented patient."
LABEL = "Invented emergency label"


@pytest.fixture
def other_patient(supervisor, female):
    return Patient.objects.get(
        pk=create_patient(
            actor=supervisor,
            sex=female,
            family_name="Zzmoved",
            given_names="Qqmoved",
            birth_date=date(1984, 4, 4),
        ).pk
    )


def move(supervisor, case_id, target):
    case = Case.objects.get(pk=case_id)
    source = Patient.objects.get(pk=case.patient_id)
    return issued.move_case(
        actor=supervisor,
        case_id=case.pk,
        expected_revision=case.revision,
        from_patient=source.pk,
        from_revision=source.revision,
        to_patient=target.pk,
        to_revision=target.revision,
        reason=REASON,
    )


def cancel(accessioner, case_id):
    case = Case.objects.get(pk=case_id)
    return issued.cancel_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
    )


def test_a_move_ends_every_use_in_force_on_the_case_and_no_other(
    client, supervisor, user_with_emergency, a_case, other_case, other_patient, make_use, make_user
):
    from emergency.tests.conftest import emergency_permission

    other_person = make_user("second-holder", "histotechnologist")
    other_person.user_permissions.add(emergency_permission())
    in_force = make_use(user_with_emergency, a_case)
    second = make_use(other_person, a_case)
    over = make_use(user_with_emergency, a_case, over=True)
    elsewhere = make_use(user_with_emergency, other_case)
    move(supervisor, a_case.pk, other_patient)

    ends = {end.use_id: end for end in EmergencyUseEnd.objects.all()}
    assert set(ends) == {in_force.pk, second.pk}
    for use in (in_force, second):
        end = ends[use.pk]
        assert end.cause == EndCause.CASE
        assert use.started_at <= end.ended_at < use.ends_at
    assert over.pk not in ends and elsewhere.pk not in ends
    events = AuditEvent.objects.filter(action=services.ENDED, after__cause=EndCause.CASE)
    assert sorted(int(e.object_id) for e in events) == sorted([in_force.pk, second.pk])
    assert {e.actor_id for e in events} == {supervisor.pk}
    # The person's next reveal is refused; the use on the other case still gives.
    client.force_login(user_with_emergency)
    assert client.post(name_reveal(a_case)).status_code == 403
    with transaction.atomic():
        assert grants.locked_grant(user_with_emergency, other_case.pk) == elsewhere


def test_a_use_ended_by_a_move_is_reviewed_with_that_end(
    client, supervisor, reviewer, user_with_emergency, a_case, other_patient, make_use
):
    use = make_use(user_with_emergency, a_case)
    move(supervisor, a_case.pk, other_patient)
    (end,) = EmergencyUseEnd.objects.filter(use=use)
    assert selectors.shown_to_reviewer(use) == ([], f"case-{end.pk}")
    client.force_login(reviewer)
    page = client.get(reverse("emergency:use", args=[use.pk]))
    assert page.status_code == 200
    assert b"Ended: the case was moved to another patient or cancelled" in page.content
    assert page.context["form"] is not None
    sent = {field.name: field.value() for field in page.context["form"].hidden_fields()}
    sent.update(outcome="appropriate", note="Checked: the case was moved meanwhile.")
    assert client.post(reverse("emergency:use", args=[use.pk]), sent).status_code == 302
    # The review recorded no authority end of its own.
    assert list(EmergencyUseEnd.objects.filter(use=use).values_list("cause", flat=True)) == [
        EndCause.CASE
    ]


def test_a_cancellation_ends_the_use_and_no_use_starts_on_a_cancelled_case(
    client, accessioner, user_with_emergency, a_case, lab_settings, make_use
):
    use = make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    detail = reverse("cases:detail", args=[a_case.pk])
    assert reverse("emergency:end", args=[use.pk]).encode() in client.get(detail).content
    cancel(accessioner, a_case.pk)
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.CASE
    page = client.get(detail)
    start = reverse("emergency:start", args=[a_case.pk])
    assert page.status_code == 200 and page.context["emergency_offer"] is False
    assert start.encode() not in page.content  # the page help names the action; no link to it
    assert reverse("emergency:end", args=[use.pk]).encode() not in page.content
    assert client.get(start).status_code == 404
    with pytest.raises(Case.DoesNotExist):
        services.start(
            actor=user_with_emergency,
            case_id=a_case.pk,
            reason=lab_settings.reasons[0],
            explanation="The ward called after the case was cancelled.",
            settings_revision=lab_settings.revision,
        )


def test_a_use_a_cancellation_ended_still_awaits_review_on_the_administrators_figure(
    accessioner, reviewer, user_with_emergency, a_case, make_use
):
    """Cancelling a case ends a use in force on it, not the use's review: the Administrator's
    dashboard figure "Emergency access uses awaiting review" keeps counting it, as the list it
    opens keeps showing it, until someone reviews it."""
    from django.utils import timezone

    from core import dashboards
    from core.models import Lab

    use = make_use(user_with_emergency, a_case)
    figure = next(f for f in dashboards.figures() if f.key == "emergency_uses_awaiting_review")
    reading = dashboards.Reading(
        reader=reviewer, roles=frozenset({"admin"}), now=timezone.now(), lab=Lab.objects.first()
    )
    assert dashboards.measure(figure, reading)["count"] == 1
    cancel(accessioner, a_case.pk)
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.CASE
    assert dashboards.measure(figure, reading)["count"] == 1
    assert list(selectors.awaiting_review(reviewer).values_list("pk", flat=True)) == [use.pk]


@pytest.mark.parametrize("route", ["name", "age", "label", "download"])
def test_on_a_cancelled_case_the_capability_reveals_and_a_use_never_does(
    route, client, accessioner, accession_args, user_with_emergency, make_user, make_use
):
    args = accession_args()
    args["parts"][0]["container_label"] = LABEL
    case = accession_case(
        actor=accessioner, files=[inspect_bytes("scan.txt", b"synthetic scan")], **args
    )
    cancel(accessioner, case.pk)
    # A use recorded directly on the cancelled case (no service starts one there): it gives nothing.
    make_use(user_with_emergency, case)
    urls = {
        "name": ("post", name_reveal(case)),
        "age": ("post", reverse("cases:collection-age", args=[case.pk])),
        "label": (
            "post",
            reverse("cases:container-label", args=[case.pk, Part.objects.get(case_id=case.pk).pk]),
        ),
        "download": ("get", reverse("attachments:download", args=[Attachment.objects.get().pk])),
    }
    method, url = urls[route]
    client.force_login(user_with_emergency)
    assert getattr(client, method)(url).status_code in (403, 404)
    assert not AccessRecord.objects.filter(emergency_use_id__isnull=False).exists()
    holder = make_user("holder", "client_services", grant=True)
    client.force_login(holder)
    assert getattr(client, method)(url).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_a_move_waits_for_a_reveal_under_way_and_ends_the_use_after_it(
    client, monkeypatch, supervisor, user_with_emergency, a_case, other_patient, make_use
):
    """The reveal holds the use FOR SHARE until its record is written; the move, which locks the
    use FOR UPDATE after the case, waits for it, and the end comes after the read."""
    import time

    use = make_use(user_with_emergency, a_case)
    ready = Queue()
    work = []
    record_now = records.record_now

    def moving():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                ready.put(cursor.fetchone()[0])
            move(supervisor, a_case.pk, other_patient)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as worker:

        def while_held(*args, **kwargs):
            work.append(worker.submit(moving))
            peer = ready.get(timeout=15)
            with connection.cursor() as cursor:
                deadline = time.monotonic() + 15
                while True:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [peer])
                    if cursor.fetchone()[0]:
                        break
                    assert time.monotonic() < deadline, "Expected the move to wait for the reveal"
                    time.sleep(0.01)
            return record_now(*args, **kwargs)

        monkeypatch.setattr(records, "record_now", while_held)
        client.force_login(user_with_emergency)
        assert client.post(name_reveal(a_case)).status_code == 200
        work[0].result(timeout=30)
    read = AccessRecord.objects.get(emergency_use_id=use.pk)
    end = EmergencyUseEnd.objects.get(use=use)
    assert end.cause == EndCause.CASE and read.occurred_at < end.ended_at
    assert Case.objects.get(pk=a_case.pk).patient_id == other_patient.pk


@pytest.mark.django_db(transaction=True)
def test_unapplying_the_third_cause_is_refused_while_a_case_end_exists(
    supervisor, user_with_emergency, a_case, other_patient, make_use
):
    use = make_use(user_with_emergency, a_case)
    move(supervisor, a_case.pk, other_patient)
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.CASE
    try:
        with pytest.raises(Exception, match="stays applied"):
            call_command("migrate", "emergency", "0002", interactive=False, verbosity=0)
    finally:
        call_command("migrate", interactive=False, verbosity=0)


def test_the_review_evidence_of_a_moved_case_names_its_end(
    supervisor, reviewer, user_with_emergency, a_case, other_patient, make_use
):
    use = make_use(user_with_emergency, a_case)
    before = shown(use, reviewer)  # issued while the use was in force (no form then)
    move(supervisor, a_case.pk, other_patient)
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        services.record_review(
            actor=reviewer, use_id=use.pk, outcome="appropriate", note="Seen.", shown=before
        )
    services.record_review(
        actor=reviewer,
        use_id=use.pk,
        outcome="appropriate",
        note="Seen after the move.",
        shown=shown(use, reviewer),
    )


def test_cancelling_a_case_without_uses_writes_no_end(accessioner, a_case):
    cancel(accessioner, a_case.pk)
    assert not EmergencyUseEnd.objects.exists()


def test_the_hook_is_registered_once():
    assert corrections.CASE_LEFT_HOOKS.count(services.end_for_case) == 1


def test_a_second_client_sees_nothing_after_the_move(
    supervisor, user_with_emergency, a_case, other_patient, make_use
):
    make_use(user_with_emergency, a_case)
    owner = Client()
    owner.force_login(user_with_emergency)
    assert owner.post(name_reveal(a_case)).status_code == 200
    move(supervisor, a_case.pk, other_patient)
    assert owner.post(reverse("cases:collection-age", args=[a_case.pk])).status_code == 403


def application_clock(monkeypatch, offset_seconds):
    """The web process's clock `offset_seconds` from the database's, both ticking (as the review's
    reproduction of CC-06 sets it)."""
    import time
    from datetime import timedelta

    from django.utils import timezone

    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        database_now = cursor.fetchone()[0]
    began = time.monotonic()
    monkeypatch.setattr(
        timezone,
        "now",
        lambda: database_now + timedelta(seconds=offset_seconds + time.monotonic() - began),
    )


@pytest.mark.parametrize("offset", [0, 10, -10], ids=["same", "ahead", "behind"])
def test_a_cancellation_its_correction_and_the_end_it_causes_carry_one_time(
    monkeypatch, accessioner, user_with_emergency, a_case, make_use, offset
):
    """Review CC-06: what a cancellation writes in its transaction carries one time, read after
    every lock it takes: the cancellation, its correction and the emergency end it causes, which is
    never dated before it, whichever way the web process's clock runs."""
    application_clock(monkeypatch, offset)
    use = make_use(user_with_emergency, a_case)
    record = cancel(accessioner, a_case.pk)
    end = EmergencyUseEnd.objects.get(use=use)
    case = Case.objects.get(pk=a_case.pk)
    assert record.recorded_at == case.cancelled_at == end.ended_at
    assert use.started_at <= end.ended_at
    event = AuditEvent.objects.get(action="case.cancelled", object_id=str(a_case.pk))
    assert event.after["cancelled_at"] == case.cancelled_at.isoformat()


@pytest.mark.parametrize("offset", [0, 10, -10], ids=["same", "ahead", "behind"])
def test_a_move_and_the_end_it_causes_carry_one_time(
    monkeypatch, supervisor, user_with_emergency, a_case, other_patient, make_use, offset
):
    application_clock(monkeypatch, offset)
    use = make_use(user_with_emergency, a_case)
    record = move(supervisor, a_case.pk, other_patient)
    assert record.recorded_at == EmergencyUseEnd.objects.get(use=use).ended_at
