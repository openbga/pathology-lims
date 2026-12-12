"""Report notices belong to the signed-in account, including before the first save."""

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client as Browser
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from clients import report_preferences
from clients.models import PortalAccess, ReportNoticePreference
from core.concurrency import record_token
from core.models import AuditEvent
from reports.tests.test_concurrency import race

pytestmark = pytest.mark.django_db


@pytest.fixture
def reader(clinic, make_user):
    return make_user("notice-reader", client=clinic)


def home(client):
    response = client.get(reverse("portal:home"))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    return response


def post(client, state, **extra):
    return client.post(
        reverse("portal:report-notices"), {"original_state": state, **extra}, follow=True
    )


def token(user):
    return record_token(report_preferences.preference_for(user))


def test_choice_is_account_specific_and_preserves_home_query_count(
    client, reader, hospital, make_user
):
    other = make_user("another-reader", client=hospital)
    PortalAccess.objects.create(user=reader, client=reader.client, whole_organization=True)
    client.force_login(reader)
    with CaptureQueriesContext(connection) as queries:
        first = home(client)
    assert first.context["report_notices"] and b"Turn off notices" in first.content
    assert not ReportNoticePreference.objects.exists()
    off = post(client, first.context["report_notice_state"], user=other.pk)
    assert b"Report notices are now off" in off.content and b"Turn on notices" in off.content
    assert not off.context["report_notices"]
    with CaptureQueriesContext(connection) as saved_queries:
        assert not home(client).context["report_notices"]
    assert len(queries) == len(saved_queries)
    assert ReportNoticePreference.objects.get().user == reader
    events = AuditEvent.objects.filter(action="report_notices.changed")
    event = events.get()
    assert event.actor == reader and event.object_id == str(reader.pk)
    assert event.before == {"enabled": True} and event.after == {"enabled": False}
    # A stale button, including one from a different account, never reverses a newer choice.
    for value in (first.context["report_notice_state"], token(other), "", "bad"):
        refused = post(client, value)
        assert b"Report notices were not changed" in refused.content
        assert not refused.context["report_notices"]
    assert events.count() == 1
    on = post(client, off.context["report_notice_state"])
    assert on.context["report_notices"] and b"Report notices are now on" in on.content
    assert events.count() == 2
    restored = events.exclude(pk=event.pk).get()
    assert restored.before == event.after and restored.after == event.before
    assert not ReportNoticePreference.objects.filter(user=other).exists()
    # The choice has returned to its original value, but the original button is still stale.
    assert post(client, first.context["report_notice_state"]).context["report_notices"]


def test_post_only_requires_csrf_and_portal_account(client, reader, make_user):
    url = reverse("portal:report-notices")
    state = token(reader)
    assert reverse("account_login") in client.post(url).url
    staff = make_user("notice-staff", "admin")
    client.force_login(staff)
    assert client.post(url, {"original_state": state}).status_code == 403
    with pytest.raises(PermissionDenied):
        report_preferences.change_preference(actor=staff, expected=state)
    strict = Browser(enforce_csrf_checks=True)
    strict.force_login(reader)
    assert strict.get(url).status_code == 405
    assert strict.post(url, {"original_state": state}).status_code == 403
    assert not ReportNoticePreference.objects.exists()


@pytest.mark.parametrize("change", ["moved", "inactive"])
def test_save_rechecks_account_under_lock(reader, hospital, change):
    state = token(reader)
    type(reader).objects.filter(pk=reader.pk).update(
        **({"client": hospital} if change == "moved" else {"is_active": False})
    )
    with pytest.raises(PermissionDenied):
        report_preferences.change_preference(actor=reader, expected=state)
    assert not ReportNoticePreference.objects.exists()


def test_preference_and_audit_roll_back_together(reader, monkeypatch):
    def refuse(**_):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(report_preferences, "record_event", refuse)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        report_preferences.change_preference(actor=reader, expected=token(reader))
    assert not ReportNoticePreference.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_two_first_saves_of_one_choice_take_turns(reader):
    state = token(reader)

    def switch():
        return report_preferences.change_preference(actor=reader, expected=state)

    result = race([switch, switch])
    assert sorted(kind for kind, _ in result) == ["ok", "refused"]
    row = ReportNoticePreference.objects.get()
    assert row.revision == 1 and not row.enabled
    assert AuditEvent.objects.filter(action="report_notices.changed").count() == 1
