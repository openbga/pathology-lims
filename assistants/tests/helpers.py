"""Synthetic accounts, policies and grants shared by the assistant tests."""

import base64
import hashlib
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep

import pytest
from django.contrib.auth.models import Group
from django.db import connection, connections
from django.utils import timezone

from accounts.models import User
from assistants import base, policy
from assistants.models import Client, Connection

ISSUER = "https://lab.example"
RESOURCE = ISSUER + "/mcp"
HOST = "assistant.example"
ID = f"https://{HOST}/client.json"
CALLBACK = f"https://{HOST}/return"
REASON = "Review of the service for the support team"
PASSWORD = "test-password-729!"
REGISTRATION = {
    "name": "Example reader",
    "client_id": ID,
    "redirect_uris": [CALLBACK],
    "is_active": True,
    "agreement": "",
    "case_work": False,
    "clinical_text": False,
    "patient_identity": False,
}


def challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def account(name, role=None, **kwargs):
    kwargs.setdefault("password", PASSWORD)
    user = User.objects.create_user(name, f"{name}@example.invalid", **kwargs)
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


def update(admin, **changes):
    old = base.current_policy()
    return policy.save_policy(
        actor=admin,
        expected_revision=old.revision,
        reason=REASON,
        new={**policy.values(old, policy.POLICY_FIELDS), **changes},
    )


def register(admin, client=None, **changes):
    before = policy.values(client, policy.CLIENT_FIELDS) if client else REGISTRATION
    policy.save_client(
        actor=admin,
        pk=client.pk if client else None,
        expected_revision=client.revision if client else 0,
        reason=REASON,
        new={**before, **changes},
    )
    return Client.objects.get(client_id=before["client_id"])


def connect(user, registration=None, **kwargs):
    terms = {
        "tools": ["whoami"],
        "client_id": ID,
        "client_name": REGISTRATION["name"],
        "resource": RESOURCE,
        "redirect_uri": CALLBACK,
        "expires_at": timezone.now() + timedelta(days=30),
        # As an approval binds it (assistants.authorization.approve): a new password ends it.
        "password_digest": base.password_digest(user),
        **dict(
            zip(("deactivation_seen", "compromised_seen"), base.revocation_marks(user), strict=True)
        ),
    }
    return Connection.objects.create(user=user, registration=registration, **(terms | kwargs))


def waiting(pool, function, *args, **kwargs):
    """Return the worker's result handle only once it waits on this transaction's locks."""
    ready = Queue()

    def run():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '20s'")
                cursor.execute("SELECT pg_backend_pid()")
                ready.put(cursor.fetchone()[0])
            return function(*args, **kwargs)
        finally:
            connections.close_all()

    future = pool.submit(run)
    worker = ready.get(timeout=10)
    deadline = monotonic() + 10
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [worker])
            if cursor.fetchone()[0]:
                return future
            if future.done():
                future.result()
                break
            sleep(0.02)
    pytest.fail("The second transaction did not wait for the first.")
