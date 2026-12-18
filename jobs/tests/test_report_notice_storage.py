"""Upgrading the outbox preserves account and report notices and their delivery state."""

from importlib import import_module

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from clients.models import ClientContact, ReportNoticePreference
from clients.report_preferences import change_preference, preference_for
from core.concurrency import record_token
from jobs import outbox
from jobs.models import Notice, NoticeStatus
from jobs.registry import REPORT_READY, REPORT_READY_EVENT

pytestmark = pytest.mark.django_db
OLD = [("jobs", "0001_initial"), ("clients", "0005_patient_identifier_schemes")]
NEW = [("jobs", "0002_report_notices"), ("clients", "0006_report_notices")]


def report(**changes):
    defaults = dict(
        topic=REPORT_READY,
        object_id=17,
        reference="S26-000123",
        events=[REPORT_READY_EVENT],
        next_attempt_at=timezone.now(),
    )
    return Notice.objects.create(**{**defaults, **changes})


@pytest.fixture
def contact(clinic):
    return ClientContact.objects.create(
        client=clinic, name="Example desk", email="desk@example.invalid"
    )


def test_database_requires_one_recipient_and_fixed_report_payload(contact, clinic_portal):
    for values in (
        {},
        {"contact": contact, "recipient": clinic_portal},
        {"contact": contact, "topic": "accounts.security"},
        {
            "recipient": clinic_portal,
            "topic": "accounts.security",
            "report_client_id": clinic_portal.client_id,
        },
        {"contact": contact, "data": {"text": "hidden"}},
        {"recipient": clinic_portal, "events": ["extra"]},
        {"contact": contact, "reference": "other"},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            report(**values)
    for route in ({"recipient": clinic_portal}, {"contact": contact}):
        report(**route)
        with pytest.raises(IntegrityError), transaction.atomic():
            report(**route)
        report(**route, object_id=18)
    assert Notice.objects.count() == 4


def test_outbox_still_refuses_marked_fields_for_a_contact(contact):
    with pytest.raises(ValueError, match="never carries patient information"):
        outbox.record(
            topic=REPORT_READY,
            contact=contact,
            object_id=9,
            reference="S26-000123",
            events=[REPORT_READY_EVENT],
            data={"family_name": "Example"},
        )
    assert not Notice.objects.exists()


def test_delivery_marker_is_only_for_a_sent_report_and_unique_within_version(
    contact, clinic_portal
):
    sent = {"sent_at": timezone.now(), "status": NoticeStatus.SENT}
    marker = "a" * 64
    for values in (
        {"mailbox_marker": marker},
        sent,
        {**sent, "mailbox_marker": contact.email},
        {**sent, "mailbox_marker": marker, "topic": "accounts.security"},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            report(recipient=clinic_portal, **values)
    report(recipient=clinic_portal, mailbox_marker=marker, **sent)
    with pytest.raises(IntegrityError), transaction.atomic():
        report(contact=contact, mailbox_marker=marker, **sent)
    report(contact=contact, mailbox_marker=marker, object_id=18, **sent)


@pytest.mark.django_db(transaction=True)
def test_reverse_and_upgrade_keep_existing_user_notices(clinic_portal):
    try:
        previous = MigrationExecutor(connection).migrate(OLD)
        OldNotice = previous.apps.get_model("jobs", "Notice")
        now = timezone.now()
        old = OldNotice.objects.create(
            recipient_id=clinic_portal.pk,
            topic="accounts.security",
            reference="Account",
            object_id=clinic_portal.pk,
            events=["authenticator_added"],
            next_attempt_at=now,
            status=NoticeStatus.WAITING,
            attempts=2,
            last_error="OSError",
        )
        saved = OldNotice.objects.values().get(pk=old.pk)
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    assert Notice.objects.values().get(pk=old.pk) == {
        **saved,
        "contact_id": None,
        "mailbox_marker": "",
        "report_client_id": None,
    }
    # A previous web process can still record account notices while deployment overlaps.
    overlap = OldNotice.objects.create(**{k: v for k, v in saved.items() if k != "id"})
    assert Notice.objects.get(pk=overlap.pk).mailbox_marker == ""
    assert preference_for(clinic_portal).enabled and not ReportNoticePreference.objects.exists()
    # The personal setting has no effect on mandatory account notices.
    change_preference(actor=clinic_portal, expected=record_token(preference_for(clinic_portal)))
    assert outbox.attempt(old.pk) == "sent"
    assert Notice.objects.get(pk=old.pk).mailbox_marker == ""


@pytest.mark.django_db(transaction=True)
def test_organization_upgrade_preserves_report_retries_and_prevents_losing_scope(
    clinic_portal, contact, clinic, other_clinic
):
    previous = [("jobs", "0002_report_notices")]
    try:
        state = MigrationExecutor(connection).migrate(previous)
        OldNotice = state.apps.get_model("jobs", "Notice")
        fields = {
            "topic": REPORT_READY,
            "object_id": 17,
            "reference": "S26-000123",
            "events": [REPORT_READY_EVENT],
            "next_attempt_at": timezone.now(),
        }
        OldNotice.objects.create(**fields, contact_id=contact.pk, attempts=1, last_error="OSError")
        OldNotice.objects.create(
            **fields,
            recipient_id=clinic_portal.pk,
            attempts=1,
            status=NoticeStatus.SENT,
            sent_at=timezone.now(),
            mailbox_marker="a" * 64,
        )
        rows = list(OldNotice.objects.values())
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    assert list(Notice.objects.values()) == [{**row, "report_client_id": None} for row in rows]
    overlap = OldNotice.objects.create(**(fields | {"object_id": 18}), contact_id=contact.pk)
    assert Notice.objects.get(pk=overlap.pk).report_client_id is None
    new = report(contact=contact, report_client=clinic, object_id=19)
    ClientContact.objects.filter(pk=contact.pk).update(client=other_clinic)
    with pytest.raises(ProtectedError) as error:
        clinic.delete()
    assert new in error.value.protected_objects
    try:
        with pytest.raises(DatabaseError, match="Keep the original organization"):
            MigrationExecutor(connection).migrate(previous)
        assert Notice.objects.get(pk=new.pk).report_client == clinic
    finally:
        # Django can already have reversed downstream cytology and consultation
        # migrations before the notice history prevents reversing jobs.0003.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())


def test_reverse_guards_protect_dependent_notices_and_preferences(clinic_portal, contact):
    with connection.cursor() as cursor:
        jobs, clients = [
            import_module(f"{app}.migrations.{name}").REVERSE_GUARD for app, name in NEW
        ]
        for guard in (jobs, clients):
            cursor.execute(guard)
        report(contact=contact)
        with pytest.raises(DatabaseError, match="report notices exist"), transaction.atomic():
            cursor.execute(jobs)
        change_preference(actor=clinic_portal, expected=record_token(preference_for(clinic_portal)))
        with (
            pytest.raises(DatabaseError, match="preferences or their history"),
            transaction.atomic(),
        ):
            cursor.execute(clients)
