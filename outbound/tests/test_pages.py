"""The administrators' pages, and the dashboard figure that opens them."""

import pytest
from django.urls import reverse
from django.utils import timezone

from outbound import outbox, services
from outbound.models import OutboundMessage, Status
from reports.selectors import Damaged
from tests.test_admin_dashboard import dashboard, figures

from .conftest import FOLDER

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def signed_in(client, administrator):
    client.force_login(administrator)
    return client


def fail(message, monkeypatch):
    monkeypatch.setitem(outbox.BUILDERS, message.kind, (lambda pk: b"another", ".json"))
    assert outbox.attempt(message.pk)[0] == "failed"
    monkeypatch.undo()


def urls(message):
    return (
        reverse("outbound:messages"),
        reverse("outbound:message", args=[message.pk]),
        reverse("outbound:resend", args=[message.pk]),
        reverse("outbound:targets"),
        reverse("outbound:target-create"),
        reverse("outbound:target-edit", args=[message.target_id]),
    )


def test_other_staff_portal_accounts_and_visitors_open_no_page(
    client, signed, supervisor, make_user, clinic
):
    for url in urls(signed):
        assert client.get(url).status_code == 302
    for user in (supervisor, make_user("clinic_portal", client=clinic)):
        client.force_login(user)
        for url in urls(signed):
            assert client.get(url).status_code in (403, 404)


def test_a_failed_message_counts_until_it_is_resent(signed_in, signed, identified, monkeypatch):
    figure = figures(dashboard(signed_in))["outbound_messages_failed"]
    assert figure["count"] == 0
    fail(signed, monkeypatch)
    figure = figures(dashboard(signed_in))["outbound_messages_failed"]
    signed.refresh_from_db()
    assert (figure["count"], figure["oldest_at"]) == (1, signed.first_attempt_at)
    listed = signed_in.get(figure["url"])
    assert [row.pk for row in listed.context["page_obj"]] == [signed.pk]
    page = signed_in.get(reverse("outbound:message", args=[signed.pk])).content.decode()
    assert (
        "no longer the one that was queued" in page
        and f'href="{reverse("outbound:resend", args=[signed.pk])}"' in page
    )
    for text in (page, listed.content.decode()):
        assert identified.family_name not in text and signed.payload_sha256 not in text

    url = reverse("outbound:resend", args=[signed.pk])
    refused = signed_in.post(url, {"reason": ""})
    assert refused.status_code == 200 and OutboundMessage.objects.count() == 1
    done = signed_in.post(url, {"reason": "The software changed"})
    again = OutboundMessage.objects.get(resends=signed)
    assert done["Location"] == reverse("outbound:message", args=[again.pk])
    page = signed_in.get(done["Location"]).content.decode()
    assert "The software changed" in page
    assert reverse("outbound:resend", args=[again.pk]) not in page  # still waiting
    assert figures(dashboard(signed_in))["outbound_messages_failed"]["count"] == 0
    assert signed_in.get(url).status_code == 302  # already resent
    shown = signed_in.get(reverse("outbound:messages"), {"status": "failed_resent"})
    assert [row.pk for row in shown.context["page_obj"]] == [signed.pk]


def test_targets_are_added_and_changed_and_show_a_missing_folder(signed_in, root):
    create = reverse("outbound:target-create")
    assert signed_in.post(create, {"name": "Engine", "folder": "../x"}).status_code == 200
    assert signed_in.post(create, {"name": "Engine", "folder": FOLDER}).status_code == 302
    assert signed_in.post(create, {"name": "Other", "folder": "other"}).status_code == 302
    listed = signed_in.get(reverse("outbound:targets"))
    rows = {row.name: row for row in listed.context["page_obj"]}
    assert (rows["Engine"].found, rows["Other"].found) == (True, False)
    edit = reverse("outbound:target-edit", args=[rows["Other"].pk])
    data = {"name": "Other", "folder": "other", "expected_revision": 1, "reason": "Unused"}
    assert signed_in.post(edit, data).status_code == 302
    stale = signed_in.post(edit, {**data, "name": "Third"})
    assert services.CHANGED in stale.context["form"].non_field_errors()
    assert stale.context["form"]["name"].value() == "Third"


def test_the_list_keeps_a_query_budget(
    signed_in, signed, administrator, django_assert_max_num_queries
):
    for number in range(30):
        message = OutboundMessage.objects.order_by("-pk").first()
        now = timezone.now()
        OutboundMessage.objects.filter(pk=message.pk).update(
            status=Status.SENT,
            attempts=1,
            first_attempt_at=now,
            last_attempt_at=now,
            settled_at=now,
        )
        services.resend(actor=administrator, message_id=message.pk, reason=f"Again {number}")
    with django_assert_max_num_queries(30):
        response = signed_in.get(reverse("outbound:messages"))
    assert len(response.context["page_obj"]) == 25
    assert signed_in.get(reverse("outbound:message", args=[signed.pk])).status_code == 200


def test_a_damaged_report_is_refused_with_its_reason(signed_in, signed, monkeypatch):
    def damaged(pk):
        raise Damaged

    monkeypatch.setitem(outbox.BUILDERS, signed.kind, (damaged, ".json"))
    assert outbox.deliver_due() == {"messages_failed": 1}
    url = reverse("outbound:resend", args=[signed.pk])
    refused = signed_in.post(url, {"reason": "Try again"})
    assert refused.status_code == 200
    assert services.DAMAGED in refused.context["form"].non_field_errors()
    assert OutboundMessage.objects.count() == 1


def test_the_pages_never_read_the_report(signed_in, signed):
    listed = signed_in.get(reverse("outbound:messages")).context["page_obj"][0]
    shown = signed_in.get(reverse("outbound:message", args=[signed.pk])).context["message"]
    for message in (listed, shown):
        assert {"content", "content_sha256"} <= message.version.get_deferred_fields()
