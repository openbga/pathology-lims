"""An approval is fixed at consent. Later changes do not rewrite the history."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from assistants import base
from assistants.models import Activity, Connection, Credential
from core.security_settings import in_force

from .helpers import account, connect, register, update

pytestmark = pytest.mark.django_db


def _switch():
    rows = {row.key: row for group in in_force() for row in group.facts}
    return rows["assistant-access"]


def _refused(operation, match=None):
    with pytest.raises(DatabaseError, match=match), transaction.atomic():
        operation()


def _code(row, digest="0"):
    return Credential.objects.create(
        connection=row,
        digest=digest * 64,
        kind=Credential.Kind.CODE,
        challenge="a" * 43,
        expires_at=timezone.now() + timedelta(minutes=1),
    )


def test_settings_say_off_until_an_administrator_switches_access_on(settings):
    settings.PUBLIC_URL = "https://lab.example"
    fact = _switch()
    assert (fact.label, fact.value) == ("Assistant access", "Off")
    assert fact.note == "No administrator has switched on assistant access."


def test_settings_name_the_person_who_switched_access_not_the_last_editor(settings):
    settings.PUBLIC_URL = "https://lab.example"
    owner = account("first-manager", "admin")
    other = account("other-manager", "admin")
    assert _switch().value == "Off"
    update(owner, is_enabled=True, roles=["admin"])
    update(other, idle_days=6)
    fact = _switch()
    assert fact.value == "On" and f"Last switched by {owner}." in fact.note
    assert str(other) not in fact.note
    update(other, is_enabled=False)
    fact = _switch()
    assert fact.value == "Off" and f"Last switched by {other}." in fact.note


def test_settings_warn_when_the_address_is_not_an_https_origin(settings):
    settings.PUBLIC_URL = "http://lab.example"
    update(account("manager", "admin"), is_enabled=True, roles=["admin"])
    fact = _switch()
    assert fact.value == "On" and "PUBLIC_URL is an HTTPS origin" in fact.note
    settings.PUBLIC_URL = "https://lab.example"
    assert "PUBLIC_URL" not in _switch().note


def test_activity_is_append_only_and_connections_are_never_deleted():
    user = account("reader", "client_services")
    approval = connect(user)
    item = base.record(Activity.Action.APPROVAL, connection=approval)
    history = Activity.objects.filter(pk=item.pk)
    _refused(lambda: history.update(outcome=Activity.Outcome.DENIED), "cannot")
    _refused(lambda: history.update(client_name="Renamed"))
    _refused(history.delete)
    _refused(Activity.objects.all().delete)
    _refused(Connection.objects.filter(pk=approval.pk).delete)
    assert history.get().outcome == Activity.Outcome.ALLOWED
    assert Connection.objects.filter(pk=approval.pk).exists()


@pytest.mark.parametrize(
    "change",
    [
        {"tools": ["whoami", "other"]},
        {"tools": []},
        {"redirect_uri": "https://assistant.example/elsewhere"},
        {"client_id": "another"},
        {"client_name": "Another"},
        {"resource": "https://lab.example/other"},
        {"expires_at": timezone.now() + timedelta(days=120)},
        {"approved_at": timezone.now() - timedelta(days=1)},
    ],
)
def test_approval_terms_never_change(change):
    approval = connect(account("reader", "client_services"))
    _refused(
        lambda: Connection.objects.filter(pk=approval.pk).update(**change), "cannot be changed"
    )
    approval.refresh_from_db()
    assert approval.tools == ["whoami"] and approval.registration_id is None


def test_the_approval_stays_bound_to_its_registration():
    admin = account("manager", "admin")
    registered = register(admin)
    approval = connect(account("reader", "client_services"), registered)
    approvals = Connection.objects.filter(pk=approval.pk)
    _refused(lambda: approvals.update(registration=None), "cannot be changed")
    approval.refresh_from_db()
    assert approval.registration_id == registered.pk


def test_the_approval_cannot_move_to_another_account():
    approval = connect(account("reader", "client_services"))
    other = account("other", "client_services")
    _refused(lambda: Connection.objects.filter(pk=approval.pk).update(user=other))


def test_use_counters_may_change_and_an_ending_is_permanent():
    user = account("reader", "client_services")
    approval = connect(user)
    approvals = Connection.objects.filter(pk=approval.pk)
    now = timezone.now()
    assert approvals.update(calls=3, window_start=now, last_used_at=now) == 1
    _refused(lambda: approvals.update(ended_at=now), "needs a reason")
    _refused(lambda: approvals.update(ended_by=user), "needs a reason")
    _refused(lambda: approvals.update(end_reason="Stray reason"), "needs a reason")
    assert base.end(approval, actor=user, reason="Finished reviewing the trial.")
    assert not base.end(approval, actor=user, reason="Again")
    _refused(lambda: approvals.update(ended_at=None, end_reason="", ended_by=None), "revived")
    _refused(lambda: approvals.update(ended_at=now), "revived")
    _refused(lambda: approvals.update(end_reason="Rewritten"), "revived")
    _refused(lambda: approvals.update(calls=0), "revived")
    ended = approvals.get()
    assert ended.ended_at and ended.end_reason == "Finished reviewing the trial."
    assert Activity.objects.get(connection=approval).action == Activity.Action.ENDED


def test_a_used_credential_cannot_be_reset_or_reassigned():
    owner = account("exchange", "client_services")
    row = connect(owner)
    code = _code(row)
    records = Credential.objects.filter(pk=code.pk)
    assert records.update(used_at=timezone.now()) == 1
    _refused(lambda: records.update(used_at=None), "marked used once")
    _refused(lambda: records.update(used_at=timezone.now()), "marked used once")
    _refused(lambda: records.update(connection=connect(owner)), "marked used once")


def test_a_credential_may_only_be_marked_used_nothing_else_may_change():
    row = connect(account("exchange", "client_services"))
    code = _code(row)
    records = Credential.objects.filter(pk=code.pk)
    _refused(lambda: records.update(digest="1" * 64), "marked used once")
    _refused(lambda: records.update(expires_at=timezone.now() + timedelta(days=9)))
    _refused(lambda: records.update(kind=Credential.Kind.ACCESS, challenge=""))
    _refused(lambda: records.update(challenge="b" * 43))
    _refused(lambda: records.update(used_at=None))
    assert records.get().used_at is None
    assert records.update(used_at=timezone.now()) == 1


def test_reversal_is_refused_once_there_is_anything_to_protect():
    reverse = import_module("assistants.migrations.0002_protect_history").REVERSE
    with connection.cursor() as cursor:
        with transaction.atomic():
            cursor.execute(reverse)
            transaction.set_rollback(True)
        owner = account("manager", "admin")
        update(owner, is_enabled=True, roles=["admin"])
        with pytest.raises(DatabaseError, match="Cannot remove assistant"), transaction.atomic():
            cursor.execute(reverse)
