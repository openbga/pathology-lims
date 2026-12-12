"""Neighbours of review round 1's SO05 and SO09: once a version exists, its sign page's address
leads to the issued version and shows nothing live, and every page of a version shows its times as
the frozen content recorded them, whatever the zone is when they are shown. Synthetic data only."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from django.contrib.messages import get_messages
from django.test import override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from accounts.tests.test_confirm_identity import sign_in_failures
from cases.tests.conftest import PASSWORD
from reports import content, rules
from reports.models import ReportVersion
from reports.selectors import case_versions, version_facts
from reports.tests.conftest import seen_by, sign

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]


def said(response):
    return [str(message) for message in get_messages(response.wsgi_request)]


@pytest.fixture
def issued(signer, drafted):
    with override_settings(TIME_ZONE="America/New_York"):
        return sign(signer, drafted)


def test_the_sign_page_of_a_signed_case_leads_to_its_version(client, signer, drafted, issued):
    client.force_login(signer)
    response = client.get(reverse("reports:sign", args=[drafted.pk]))
    assert response.status_code == 302
    assert response.url == reverse("reports:version", args=[issued.number])
    assert said(response) == [rules.ALREADY.format(number=issued.number)]


def test_an_earlier_tab_posted_after_release_asks_for_nothing(client, signer, drafted):
    shown = seen_by(signer, drafted)
    issued = sign(signer, drafted)
    client.force_login(signer)
    response = client.post(
        reverse("reports:sign", args=[drafted.pk]),
        {"seen": shown, "confirm_password": "synthetic-wrong-entry"},
    )
    assert response.url == reverse("reports:version", args=[issued.number])
    assert sign_in_failures(signer) == []  # the password was not even checked
    assert ReportVersion.objects.count() == 1


def test_a_post_refused_because_another_attempt_signed_leads_to_the_version(
    client, signer, drafted, monkeypatch
):
    from reports import views

    shown = seen_by(signer, drafted)
    real = views.sign_out

    def rival_first(**values):
        sign(signer, drafted, seen=shown)  # another tab's attempt commits first
        return real(**values)

    monkeypatch.setattr(views, "sign_out", rival_first)
    client.force_login(signer)
    response = client.post(
        reverse("reports:sign", args=[drafted.pk]), {"seen": shown, "confirm_password": PASSWORD}
    )
    number = ReportVersion.objects.get().number
    assert response.status_code == 302
    assert response.url == reverse("reports:version", args=[number])
    assert said(response)[-1] == rules.ALREADY.format(number=number)


def test_the_content_records_its_times_in_the_laboratorys_zone(drafted, issued):
    new_york = ZoneInfo("America/New_York")
    version = ReportVersion.objects.with_content().get(pk=issued.pk)
    frozen = json.loads(version.content)
    for recorded, instant in (
        (frozen["signature"]["signed_at"], version.signed_at),
        (frozen["case"]["received_at"], drafted.received_at),
    ):
        read = datetime.fromisoformat(recorded)
        assert read == instant
        assert read.utcoffset() == instant.astimezone(new_york).utcoffset()


@pytest.mark.parametrize("zone", ["Pacific/Auckland", "UTC", "Asia/Kathmandu"])
def test_every_page_of_a_version_shows_the_signing_time_it_recorded(
    client, signer, drafted, issued, supervisor, make_user, zone
):
    version = ReportVersion.objects.with_content().get(pk=issued.pk)
    recorded = content.laboratory_display(json.loads(version.content)["signature"]["signed_at"])
    assert "(UTC-0" in recorded  # New York's
    reader = make_user("synthetic-billing-reader", "billing")  # facts only, no content
    with override_settings(TIME_ZONE=zone):
        assert version_facts(reader, issued.number).signed_display == recorded
        assert case_versions(supervisor, drafted.pk)[0].signed_display == recorded
        for person in (supervisor, reader):
            client.force_login(person)
            page = client.get(reverse("reports:version", args=[issued.number])).content.decode()
            assert recorded in page
            for route in ("cases:detail", "signout:case"):
                case_page = client.get(reverse(route, args=[drafted.pk])).content.decode()
                assert recorded in case_page, route


def test_the_closed_case_says_where_its_diagnosis_is(client, drafted, issued, make_user):
    client.force_login(make_user("synthetic-front-desk", "client_services"))
    page = strip_tags(client.get(reverse("signout:case", args=[drafted.pk])).content.decode())
    assert "A diagnosis is being drafted." not in page
    assert f"signed out: its diagnosis is in report {issued.number}" in page
