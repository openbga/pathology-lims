"""Neighbours of the follow-up findings of the outbox review: one wait for the mail server per
transaction, dispatches that follow savepoints, sending outside a transaction, the rows a notice
holds while it is sent, a busy row, and the reserved account's page. The notices are those of the
test topic in conftest.py. All data is synthetic."""

import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core import mail
from django.db import OperationalError, connection, connections, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.admin import AccountChangeForm
from accounts.models import User
from clients.models import Client
from jobs import outbox
from jobs.actor import system_account
from jobs.models import Notice, NoticeStatus

from .conftest import raise_notice

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("locmem", "client_topic", "review_database"),
]

SENT, WAITING = NoticeStatus.SENT, NoticeStatus.WAITING
HELP = "Nobody signs in as this account: it has no password, and none can be set."


class Abandon(Exception):
    """Raised to roll a transaction back."""


@pytest.fixture
def review_database(db):
    assert connection.vendor == "postgresql"
    if db_name := os.getenv("TEST_DATABASE_NAME"):
        assert connection.settings_dict["NAME"] == db_name


def _worker(work):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '450ms'")
        return work()
    finally:
        connections.close_all()


def independent(work):
    """Run one operation on a separate PostgreSQL session with a bounded lock wait."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_worker, work).result(timeout=15)


def writer_waits(write):
    """Exercise the normal writer up to commit on another session, then discard every change:
    True when it had to wait for a lock held by the open transaction."""

    def probe():
        try:
            with transaction.atomic():
                write()
                connection.check_constraints()
                transaction.set_rollback(True)
        except OperationalError as exc:
            if exc.__cause__.sqlstate != "55P03":
                raise
            return True
        return False

    return independent(probe)


@pytest.fixture
def raisers(make_user, clinic):
    """Three portal accounts of one organization, to receive notices."""
    return [make_user(f"follow_up_portal_{n}", client=clinic) for n in range(3)]


@pytest.fixture
def waiting(raisers, clinic):
    """Three recorded, committed, unattempted notices."""
    with patch.object(outbox, "send_now", return_value={}):
        for person in raisers:
            with transaction.atomic():
                raise_notice(person, clinic)
    rows = list(Notice.objects.order_by("pk"))
    assert len(rows) == 3
    assert all(row.status == WAITING and row.attempts == 0 for row in rows)
    return rows


def states(*rows):
    out = []
    for row in rows:
        row.refresh_from_db()
        out.append((row.status, row.attempts))
    return out


# One budget per transaction ----------------------------------------------------------------------


def test_first_refusal_in_one_transaction_stops_all_three_notices(raisers, clinic):
    """Three notices recorded in one transaction share one wait for the mail server: one refusal
    stops the rest."""
    with patch.object(mail.EmailMessage, "send", side_effect=ConnectionRefusedError) as transport:
        with transaction.atomic():
            for person in raisers:
                raise_notice(person, clinic)
    attempts = list(Notice.objects.order_by("pk").values_list("attempts", flat=True))
    assert (transport.call_count, attempts) == (1, [1, 0, 0])


def test_refusal_in_one_transaction_does_not_stop_the_next_transaction(raisers, clinic):
    """The budget is not shared across separate transactions: each makes its first attempt."""
    with patch.object(mail.EmailMessage, "send", side_effect=ConnectionRefusedError) as transport:
        with transaction.atomic():
            raise_notice(raisers[0], clinic)
        with transaction.atomic():
            raise_notice(raisers[1], clinic)
    attempts = list(Notice.objects.order_by("pk").values_list("attempts", flat=True))
    assert (transport.call_count, attempts) == (2, [1, 1])


def test_a_spent_wait_leaves_the_rest_for_the_scheduled_job(raisers, clinic, settings):
    """Once the one wait for the mail server (EMAIL_TIMEOUT) has been spent, the notices not yet
    tried are left waiting, counted as left for the next run."""
    settings.EMAIL_TIMEOUT = 0
    with transaction.atomic():
        notices = [raise_notice(person, clinic) for person in raisers]
    assert states(*notices) == [(SENT, 1), (WAITING, 0), (WAITING, 0)]
    assert len(mail.outbox) == 1


@pytest.mark.django_db
def test_each_change_is_its_own_transaction_inside_a_test_case(
    raisers, clinic, django_capture_on_commit_callbacks
):
    """Inside a non-transactional test every change is a transaction: two notices, two emails."""
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            raise_notice(raisers[0], clinic)
        with transaction.atomic():
            raise_notice(raisers[0], clinic)
    assert [n.status for n in Notice.objects.order_by("pk")] == [SENT, SENT]
    assert len(mail.outbox) == 2


def test_next_transaction_after_a_full_rollback_records_and_sends_afresh(raisers, clinic):
    """A dispatch from a transaction that rolled back is not reused by the next change."""
    with pytest.raises(Abandon), transaction.atomic():
        raise_notice(raisers[0], clinic)
        assert Notice.objects.count() == 1
        raise Abandon
    assert Notice.objects.count() == 0 and len(mail.outbox) == 0
    with transaction.atomic():
        raise_notice(raisers[0], clinic)
    notice = Notice.objects.get()
    assert notice.status == SENT
    assert len(mail.outbox) == 1


# Dispatches follow savepoints --------------------------------------------------------------------


def test_released_savepoint_is_sent_and_nested_rolled_back_one_is_not(waiting):
    """Notices of the outer and a released savepoint go out; a rolled-back nested one waits."""
    one, two, three = waiting
    with transaction.atomic():
        outbox.send_after_commit([one.pk])
        with transaction.atomic():
            outbox.send_after_commit([two.pk])
            with transaction.atomic():
                outbox.send_after_commit([three.pk])
                transaction.set_rollback(True)
    assert states(one, two, three) == [(SENT, 1), (SENT, 1), (WAITING, 0)]
    assert len(mail.outbox) == 2


def test_a_notice_recorded_in_a_rolled_back_savepoint_is_gone_with_its_attempt(raisers, clinic):
    """A notice recorded in a savepoint that rolls back is not in the table and is never sent; one
    recorded beside it in the outer transaction is."""
    with transaction.atomic():
        raise_notice(raisers[0], clinic)
        with transaction.atomic():
            raise_notice(raisers[1], clinic)
            assert Notice.objects.count() == 2
            transaction.set_rollback(True)
    notice = Notice.objects.get()
    assert notice.recipient_id == raisers[0].pk and notice.status == SENT
    assert [m.to for m in mail.outbox] == [[raisers[0].email]]


def test_released_savepoint_dispatch_is_dropped_when_the_outer_transaction_rolls_back(waiting):
    """Nothing is sent when the outer transaction rolls back, whatever savepoints were released."""
    one, two, _three = waiting
    with pytest.raises(Abandon), transaction.atomic():
        outbox.send_after_commit([one.pk])
        with transaction.atomic():
            outbox.send_after_commit([two.pk])
        raise Abandon
    assert states(one, two) == [(WAITING, 0), (WAITING, 0)]
    assert len(mail.outbox) == 0


# Sending outside a transaction -------------------------------------------------------------------


def test_send_after_commit_with_no_transaction_sends_at_once(waiting):
    """With no transaction open the notice is committed already, so it is sent immediately."""
    row = waiting[0]
    outbox.send_after_commit([row.pk])
    assert states(row) == [(SENT, 1)]
    assert len(mail.outbox) == 1


def test_send_after_commit_from_a_robust_commit_callback_sends(waiting):
    """A robust commit callback that asks for a first attempt gets it at once."""
    row = waiting[0]
    with transaction.atomic():
        transaction.on_commit(lambda: outbox.send_after_commit([row.pk]), robust=True)
    assert states(row) == [(SENT, 1)]
    assert len(mail.outbox) == 1


def test_send_after_commit_with_nothing_to_send_does_nothing():
    outbox.send_after_commit([])
    with transaction.atomic():
        outbox.send_after_commit([])
        assert not connection.run_on_commit
    assert mail.outbox == []


# The rows a notice holds while it is sent --------------------------------------------------------


def test_a_notice_holds_its_recipient_and_record_but_not_other_rows(
    raisers, clinic, other_clinic, make_user
):
    """While a notice is handed to the mail server, its recipient's account and its record are
    held: a change to either waits until it is sent. Other accounts and records are not."""
    bystander = make_user("follow_up_bystander", client=other_clinic)
    recipient = raisers[0]
    waited = []

    def deliver(message):
        waited.append(
            [
                writer_waits(lambda: User.objects.filter(pk=recipient.pk).update(is_active=False)),
                writer_waits(lambda: Client.objects.filter(pk=clinic.pk).update(city="Elsewhere")),
                writer_waits(lambda: User.objects.filter(pk=bystander.pk).update(is_active=False)),
                writer_waits(lambda: Client.objects.filter(pk=other_clinic.pk).update(city="Z")),
            ]
        )
        return 1

    with patch.object(mail.EmailMessage, "send", deliver):
        with transaction.atomic():
            raise_notice(recipient, clinic)
    assert waited == [[True, True, False, False]]
    assert Notice.objects.get().status == SENT


def test_a_row_being_changed_leaves_the_notice_for_a_minute_without_counting_the_attempt(
    raisers, clinic
):
    """When a row the decision rests on is being changed, the attempt is not counted and is
    tried again a minute later."""
    with patch.object(outbox, "send_now", return_value={}):
        with transaction.atomic():
            notice = raise_notice(raisers[0], clinic)
    locked, release = threading.Event(), threading.Event()

    def holder():
        try:
            with transaction.atomic():
                User.objects.select_for_update().get(pk=raisers[0].pk)
                locked.set()
                release.wait(timeout=30)
        finally:
            connection.close()

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert locked.wait(timeout=20)
        assert outbox.attempt(notice.pk) == "busy"
    finally:
        release.set()
        thread.join(timeout=20)
    notice.refresh_from_db()
    assert notice.status == WAITING and notice.attempts == 0
    assert notice.last_error == "" and notice.last_attempt_at is None
    assert notice.next_attempt_at > timezone.now() + timedelta(seconds=30)
    assert mail.outbox == []
    # Once the row is free, a later attempt sends it.
    assert outbox.deliver_due(now=notice.next_attempt_at)["sent"] == 1
    assert len(mail.outbox) == 1


def test_a_sweep_stops_after_three_failures_in_a_row(raisers, clinic, monkeypatch):
    """The scheduled job stops its sweep once the mail server has failed three times in a row, and
    counts what it left."""
    with patch.object(outbox, "send_now", return_value={}):
        for person in (*raisers, raisers[0]):
            with transaction.atomic():
                raise_notice(person, clinic)
    monkeypatch.setattr(mail.EmailMessage, "send", lambda self, *a, **kw: 0)
    counts = outbox.deliver_due()
    assert counts["retrying"] == 3 and counts["left_for_next_run"] == 1
    assert Notice.objects.filter(attempts=0).count() == 1


# The reserved account's page ---------------------------------------------------------------------


def reserved_page(client, make_user):
    client.force_login(make_user("follow_up_owner", is_superuser=True, is_staff=True))
    response = client.get(reverse("admin:accounts_user_change", args=[system_account().pk]))
    assert response.status_code == 200
    return response.content.decode()


def test_reserved_account_page_has_no_link_to_a_password_form(client, make_user):
    """The jobs' account page links to no password form and offers no password action."""
    html = reserved_page(client, make_user)
    assert not re.search(r'href="[^"]*password/?"', html)
    assert ">Set password</a>" not in html and ">Reset password</a>" not in html
    assert "No password set." in html


def test_reserved_account_form_carries_the_help_text():
    """The jobs' account's password field says nobody signs in as it and none can be set."""
    form = AccountChangeForm(instance=system_account())
    assert form.fields["password"].help_text == HELP


def test_reserved_account_page_shows_the_help_text(client, make_user):
    """The jobs' account page shows why it has no password."""
    assert HELP in reserved_page(client, make_user)


def test_ordinary_staff_account_still_offers_its_password_link(client, make_user):
    """An owner still reaches an ordinary staff account's password form from its page."""
    client.force_login(make_user("follow_up_owner2", is_superuser=True, is_staff=True))
    member = make_user("follow_up_staff", "histotechnologist", is_staff=True)
    response = client.get(reverse("admin:accounts_user_change", args=[member.pk]))
    assert response.status_code == 200
    html = response.content.decode()
    assert re.search(r'href="[^"]*password/?"', html)
    assert ">Reset password</a>" in html or ">Set password</a>" in html
    password_url = reverse("admin:auth_user_password_change", args=[member.pk])
    assert client.get(password_url).status_code == 200
