"""Fixtures for the scheduled jobs and outbox tests. The product's own notices (accounts.security)
are tested with accounts; the outbox tests here use a topic defined in this module, `test.client`:
a notice to a client's portal account about its organization, with a handler that holds the rows
its decision rests on, as a real handler does. All data is synthetic."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.models import User
from clients.models import Client
from core.models import Lab
from jobs import outbox, registry
from jobs.locks import share_lock

LOCMEM = "django.core.mail.backends.locmem.EmailBackend"
DUMMY = "django.core.mail.backends.dummy.EmailBackend"
PASSWORD = "test-password-729!"

TOPIC = "test.client"
OPENED = "opened"
CLOSED = "closed"
PHRASES = {OPENED: "Your account was opened.", CLOSED: "Your account was closed."}


def prepare_client_notice(notice):
    """Handler of the test topic: the notice applies while the recipient is an active portal
    account of the client with an address, and the client exists. The recipient's row and the
    client's row are held until the notice is sent."""
    event = next((e for e in (CLOSED, OPENED) if e in (notice.events or [])), None)
    if event is None:
        return None
    if not share_lock(Client, [notice.object_id]) or not share_lock(User, [notice.recipient_id]):
        return None
    account = User.objects.filter(pk=notice.recipient_id).first()
    if (
        account is None
        or not account.is_active
        or not account.email
        or account.client_id != notice.object_id
    ):
        return None
    client = Client.objects.get(pk=notice.object_id)
    body = f"{outbox.lab_name()}\n{client.name}\n{PHRASES[event]}\n{outbox.base_url()}\n"
    return outbox.Prepared(
        to=account.email, subject=f"{client.name}: {event}", body=body, event=event
    )


def raise_notice(recipient, client, *events):
    """What a change does inside its transaction: record a notice and ask for its first attempt
    once the change commits."""
    notice = outbox.record(
        recipient=recipient,
        topic=TOPIC,
        object_id=client.pk,
        reference=client.account_number,
        events=events or [OPENED],
    )
    outbox.send_after_commit([notice.pk])
    return notice


def client_notice_links(viewer, notices):
    """Links function of the test topic: staff roles may open the client's page, nobody else."""
    from accounts.roles import effective_roles

    if not effective_roles(viewer):
        return {}
    return {n.pk: reverse("clients:client-detail", args=[n.object_id]) for n in notices}


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def make_user(db):
    def make(name, *roles, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


@pytest.fixture
def agent(make_user):
    return make_user("agent", "client_services")


@pytest.fixture
def clinic(db):
    return Client.objects.create(name="Example Clinic", account_number="EXCLIN")


@pytest.fixture
def other_clinic(db):
    return Client.objects.create(name="Example Surgery Center", account_number="EXSURG")


@pytest.fixture
def clinic_portal(make_user, clinic):
    return make_user("clinic_portal", client=clinic)


@pytest.fixture
def lab(db):
    return Lab.objects.update_or_create(pk=1, defaults={"name": "Example Reference Laboratory"})[0]


@pytest.fixture
def locmem(settings, lab):
    """Email on: Django's in-memory backend, and a public address for links."""
    settings.EMAIL_BACKEND = LOCMEM
    settings.PUBLIC_URL = "https://pathology-lims.example.invalid"


@pytest.fixture
def client_topic(monkeypatch):
    """Register the test topic and its links function for one test."""
    monkeypatch.setitem(registry.NOTICE_TOPICS, TOPIC, "jobs.tests.conftest.prepare_client_notice")
    monkeypatch.setitem(registry.NOTICE_LINKS, TOPIC, "jobs.tests.conftest.client_notice_links")
