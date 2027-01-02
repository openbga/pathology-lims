"""Stopping the wait for a replacement of a withdrawn original: who may, when and what stays."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditEvent
from emergency.tests.test_case_moves_and_cancellations import cancel as cancel_case
from emergency.tests.test_case_moves_and_cancellations import move as move_patient
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from labels.tests.test_concurrency import waiting as blocked
from referrals import dispatch_selectors, returns, sources, stopping, waiting
from referrals.models import Source, SourceWithdrawal, WaitStop
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import immediate, scanning
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside
from .test_sources import SECOND, action, intake
from .test_sources import sent as sent
from .test_waiting import state, stop

pytestmark = pytest.mark.django_db
ACTION = "referrals.wait_stopped"


@pytest.fixture
def withdrawn(sent, supervisor):
    sources.upload(**intake(supervisor, sent))
    return sources.withdraw(**action(supervisor, sent))


def insert(withdrawal, actor, **changes):
    """A direct write, as the database sees it."""
    return WaitStop.objects.create(
        **dict(
            withdrawal=withdrawal,
            patient_id=withdrawal.patient_id,
            actor=actor,
            reason="Synthetic.",
            submission_id=uuid.uuid4(),
        )
        | changes
    )


def test_it_is_attributed_audited_and_kept(sent, withdrawn, supervisor, accessioner, client):
    fields = stop(supervisor, sent, reason="  The laboratory closed.\r\nNo copy exists. ")
    saved = stopping.stop_waiting(**fields)
    immediate()
    assert stopping.stop_waiting(**fields) == saved  # an exact retry
    with pytest.raises(ValidationError):
        stopping.stop_waiting(**(fields | {"reason": "Another reason."}))
    saved = WaitStop.objects.get()
    assert saved.withdrawal == withdrawn and saved.actor == supervisor
    assert saved.reason == "The laboratory closed.\nNo copy exists."
    assert saved.patient_id == sent.case.patient_id and saved.recorded_at >= withdrawn.recorded_at
    event = AuditEvent.objects.get(action=ACTION)
    assert event.actor == supervisor and event.reason == "" and event.before == {}
    assert event.after == {
        "case": sent.case_id,
        "dispatch": sent.pk,
        "source": withdrawn.source_id,
        "sequence": 1,
    }
    for change in (
        lambda: WaitStop.objects.update(reason="Changed."),
        WaitStop.objects.all().delete,
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            change()
    # Everyone who reads the send-out sees who stopped the wait, when and why. The request is open.
    client.force_login(accessioner)
    page = client.get(reverse("referrals:dispatch-detail", args=[sent.case_id, sent.pk]))
    text = page.content.decode()
    for shown in (
        "Stopped waiting after original 1",
        "The laboratory closed.",
        "No longer expected",
        "Report request open",
        supervisor.get_full_name() or supervisor.username,
    ):
        assert shown in text
    assert page.context["wait"].stop_token == ""
    assert dispatch_selectors.reportable().filter(pk=sent.pk).exists()


def test_only_supervisors_and_administrators_may_and_need_no_patient_capability(
    sent, withdrawn, supervisor, make_user, clinic, client
):
    fields = stop(supervisor, sent)
    url = reverse("referrals:dispatch-stop", args=[sent.case_id, sent.pk])
    others = [
        make_user(f"no-stop-{role}", role, grant=True)
        for role in ("client_services", "pathologist", "histotechnologist", "billing")
    ]
    for user in (*others, make_user("no-stop-client", client=clinic)):
        with pytest.raises(PermissionDenied):
            stopping.stop_waiting(**(fields | {"actor": user}))
        client.force_login(user)
        assert client.get(url).status_code == 403
        assert client.post(url, {"token": fields["token"], "reason": "Try."}).status_code == 403
        if user.client_id is None:
            page = client.get(reverse("referrals:dispatch-detail", args=[sent.case_id, sent.pk]))
            assert url not in page.content.decode() and page.context["wait"].report.withdrawn
            with pytest.raises(DatabaseError, match="staff authority"), transaction.atomic():
                insert(withdrawn, user)
    assert not WaitStop.objects.exists()
    plain = make_user("stop-admin", "admin")
    client.force_login(plain)
    page = client.get(url)
    assert page.status_code == 200 and "It cannot be undone." in page.content.decode()
    token = page.context["form"]["token"].value()
    missing = client.post(url, {"token": token, "reason": " "})
    assert "reason" in missing.context["form"].errors and not WaitStop.objects.exists()
    done = client.post(url, {"token": token, "reason": "Not replaced."}, follow=True)
    assert "Stopped waiting for a report." in done.content.decode()
    assert WaitStop.objects.get().actor == plain
    closed = client.get(url)
    assert "Action unavailable" in closed.content.decode() and closed.context["form"] is None


def test_it_is_refused_while_the_latest_original_is_current_or_missing(sent, supervisor):
    assert not waiting.wait_of(supervisor, sent.case_id, sent.pk, timezone.now(), None).stop_token
    sources.upload(**intake(supervisor, sent))
    earlier = sources.upload(**intake(supervisor, sent, SECOND))
    sources.withdraw(**action(supervisor, sent))
    fields = stop(supervisor, sent)
    latest = SourceWithdrawal.objects.get(source=earlier)
    # A new original ends the wait: the stop that was under review no longer applies.
    sources.upload(**intake(supervisor, sent))
    with pytest.raises(ValidationError) as refused:
        stopping.stop_waiting(**fields)
    assert refused.value.code == "changed"
    with pytest.raises(DatabaseError, match="latest original"), transaction.atomic():
        insert(latest, supervisor)
    assert not stop(supervisor, sent)["token"] and not WaitStop.objects.exists()


def test_it_is_refused_for_an_earlier_withdrawal_behind_a_current_original(sent, supervisor):
    sources.upload(**intake(supervisor, sent))
    sources.upload(**intake(supervisor, sent, SECOND))
    earlier = sources.withdraw(**action(supervisor, sent, index=1))
    assert not stop(supervisor, sent)["token"]
    with pytest.raises(DatabaseError, match="latest original"), transaction.atomic():
        insert(earlier, supervisor)


def test_a_withdrawal_has_one_stop(sent, withdrawn, supervisor):
    first, second = stop(supervisor, sent), stop(supervisor, sent)
    stopping.stop_waiting(**first)
    with pytest.raises(ValidationError):
        stopping.stop_waiting(**second)
    with pytest.raises(IntegrityError), transaction.atomic():
        insert(withdrawn, supervisor)
    assert WaitStop.objects.count() == 1


def test_it_is_refused_on_a_cancelled_case(sent, withdrawn, supervisor, accessioner, inside):
    returns.scan(**scanning(supervisor, sent, inside))
    fields = stop(supervisor, sent)
    cancel_case(accessioner, sent.case_id)
    with pytest.raises(ValidationError):
        stopping.stop_waiting(**fields)
    with pytest.raises(DatabaseError, match="active case"), transaction.atomic():
        insert(withdrawn, supervisor)
    assert not stop(supervisor, sent)["token"] and not WaitStop.objects.exists()


def test_the_database_requires_the_case_patient_a_reason_its_own_time_and_the_audit(
    sent, withdrawn, supervisor, other_patient
):
    for changes in (
        {"patient_id": other_patient.pk},
        {"reason": " "},
        {"recorded_at": withdrawn.recorded_at},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            insert(withdrawn, supervisor, **changes)
    with pytest.raises(DatabaseError, match="audit event together"), transaction.atomic():
        insert(withdrawn, supervisor)
        immediate()
    move_patient(supervisor, sent.case_id, other_patient)
    saved = stopping.stop_waiting(**stop(supervisor, sent))
    immediate()
    assert saved.patient_id == other_patient.pk != withdrawn.patient_id


def test_a_token_serves_its_own_person_send_out_and_action(sent, withdrawn, supervisor, make_user):
    fields = stop(supervisor, sent)
    for changes in (
        {"actor": make_user("another-supervisor", "supervisor")},
        {"dispatch_id": sent.pk + 1},
        {"case_id": sent.case_id + 1},
        {"token": fields["token"] + "x"},
        {"token": dispatch_selectors.detail(supervisor, sent.case_id, sent.pk).correct_token},
    ):
        with pytest.raises(ValidationError):
            stopping.stop_waiting(**(fields | changes))
    assert not WaitStop.objects.exists()


def test_the_rules_stay_once_used(sent, withdrawn, supervisor):
    reverse_sql = import_module("referrals.migrations.0005_wait_stops").REVERSE
    guard = reverse_sql[: reverse_sql.index("DROP TRIGGER")]
    with connection.cursor() as cursor:
        cursor.execute(guard)
        stopping.stop_waiting(**stop(supervisor, sent))
        with pytest.raises(DatabaseError, match="must be retained"), transaction.atomic():
            cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("original_first", [False, True])
def test_a_stop_and_an_original_at_the_same_moment_take_turns(
    sent, withdrawn, supervisor, viewer_accessioner, original_first
):
    ending = (stopping.stop_waiting, stop(supervisor, sent))
    receipt = (sources.upload, intake(viewer_accessioner, sent, SECOND))
    (winner, first), (other, last) = (receipt, ending) if original_first else (ending, receipt)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            winner(**first)
            pending = blocked(pool, other, **last)
        if original_first:
            with pytest.raises(ValidationError):
                pending.result(timeout=20)
        else:
            pending.result(timeout=20)  # the request stays open, so an original can still come
    assert WaitStop.objects.exists() != original_first
    assert Source.objects.count() == 2 and state(supervisor, sent) == ("Received", False)
