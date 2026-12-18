"""Staff workload entry points and their progressively enhanced editors."""

import re
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import pytest
from django.urls import resolve, reverse

from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY
from cases.days import laboratory_date
from cytology.models import WorkloadDay, WorkloadLimit, WorkloadPolicy
from histology.tests.conftest import he as he

from .primary_helpers import screen as screen_gynecologic
from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import screen as screen_nongynecologic
from .test_primary import marked as marked
from .test_primary import offered as offered
from .workload_helpers import admin as admin
from .workload_helpers import assess, declare, policy, today
from .workload_helpers import reviewer as reviewer

pytestmark = pytest.mark.django_db


def url(name="", user=None, **query):
    return reverse(f"cytology:workload{name}", args=[user.pk] if user else (), query=query)


def day_data(**changes):
    return {
        "hours": "4.00",
        "note": "Example work note.",
        "reason": "",
        "expected_revision": 0,
    } | changes


def test_native_setup_assessment_and_declaration(client, admin, reviewer, screener):
    client.force_login(admin)
    setup = client.get(url("-policy"))
    assert setup.status_code == 200
    assert b"Saving activates workload limits" in setup.content
    assert b">Save policy</button>" in setup.content
    assert setup.context["form"]["maximum"].value() is None
    assert setup.context["form"]["review_months"].value() is None
    response = client.post(
        url("-policy"),
        {"maximum": "65", "review_months": "9", "reason": "", "expected_revision": 0},
    )
    assert response.url == reverse("lab-profile")
    assert WorkloadPolicy.objects.get().recorded_by == admin

    client.force_login(reviewer)
    assessment = url("-assessment", screener)
    assert client.get(assessment).status_code == 200
    response = client.post(
        assessment,
        {"limit": "65", "assessed_on": today().isoformat(), "reason": "", "expected_revision": 0},
    )
    assert response.url == url("-limits")
    assert WorkloadLimit.objects.get().recorded_by == reviewer

    client.force_login(screener)
    assert client.get(url("-declaration")).status_code == 200
    response = client.post(url("-declaration"), day_data())
    assert response.url == url(day=today().isoformat())
    assert WorkloadDay.objects.get().recorded_by == screener
    page = client.get(response.url)
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert page.context["reading"].current.allowance == 32
    assert page.context["reading"].current.hours == Decimal("4.00")
    assert b"Example work note." in page.content


def test_changed_zone_keeps_selected_date_hours_and_hides_capacity(
    client, admin, reviewer, screener, settings, monkeypatch
):
    settings.TIME_ZONE = "UTC"
    policy(admin)
    assess(reviewer, screener)
    entry = declare(screener, "4")
    earlier = entry.day - timedelta(days=1)
    declare(screener, "0", day=earlier, note="Example zero hours.")
    now = datetime.combine(entry.day, time.max, tzinfo=UTC)
    client.force_login(screener)
    monkeypatch.setattr("cytology.workload_views.timezone.now", lambda: now)
    assert client.get(url()).context["reading"].current.allowance == 2

    settings.TIME_ZONE = "Pacific/Kiritimati"
    response = client.get(url())
    reading = response.context["reading"]
    assert response.status_code == 200
    assert reading.day == laboratory_date(now) == entry.day + timedelta(days=1)
    assert reading.declarations == ()
    assert reading.state == reading.current
    assert reading.current.hours is None
    assert reading.current.allowance is None
    assert reading.current.remaining is None and reading.current.excess is None
    assert b"Workload dates need review" in response.content
    assert b"Capacity is unavailable" in response.content
    assert b'href="#missing-hours"' in response.content
    assert url("-declaration", day=reading.day).encode() not in response.content
    for label in (b"Hours", b"Hours used", b"Prorated limit", b"Slides remaining"):
        empty = b"Not entered" if label.startswith(b"Hours") else b"Unavailable"
        assert b"<dt>" + label + b'</dt><dd><span class="vr-muted">' + empty in response.content

    own_history = client.get(url(day=earlier))
    edit_url = url("-declaration", day=earlier)
    assert b'href="#missing-hours"' in own_history.content
    assert edit_url.encode() not in own_history.content
    blocked = client.post(
        edit_url, day_data(hours="3", expected_revision=1, reason="Example correction.")
    )
    assert blocked.context["form"].has_error("__all__", "workload_zone")

    client.force_login(reviewer)
    response = client.get(url("-person", screener, day=earlier))
    historical = response.context["reading"]
    assert response.status_code == 200
    assert historical.declarations[0].hours == historical.current.hours == 0
    assert historical.state.maximum is None
    assert not historical.current.zone_matches
    assert historical.current.allowance is None
    assert historical.current.remaining is None and historical.current.excess is None
    assert b"Example zero hours." in response.content
    assert b"Recalculated with current settings and hours" in response.content
    assert b"Workload dates need review" in response.content
    assert b"Capacity is unavailable" in response.content


@pytest.mark.parametrize("hours", ["4.001", "NaN", "Infinity", "-1", "26"])
def test_invalid_hours_return_inline_errors_and_preserve_input(client, screener, hours):
    client.force_login(screener)
    response = client.post(url("-declaration"), day_data(hours=hours))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert response.context["form"].has_error("hours")
    assert response.context["form"]["hours"].value() == hours
    assert response.context["form"]["note"].value() == "Example work note."
    assert b"data-vr-kept" not in response.content
    assert not WorkloadDay.objects.exists()


def test_stale_declaration_retains_input_and_displays_latest_revision(client, screener):
    original = declare(screener)
    client.force_login(screener)
    stale = client.get(url("-declaration"))
    assert stale.context["form"]["expected_revision"].value() == original.sequence
    most_recent = declare(screener, "6", expected_revision=1, reason="Corrected the work hours.")
    response = client.post(
        url("-declaration"),
        day_data(expected_revision=1, hours="5", reason="Reviewed the example hours."),
        headers={"X-VR-Form": "1"},
    )
    assert response.status_code == 200
    assert response.context["form"].has_error("__all__", "stale")
    assert response.context["form"]["hours"].value() == "5"
    assert response.context["form"]["expected_revision"].value() == "1"
    assert response.context["history"][0].sequence == most_recent.sequence
    assert WorkloadDay.objects.count() == 2


def test_scoped_routes_methods_and_revoked_supervision(
    client, admin, reviewer, screener, supervisor, clinic, make_user
):
    portal = make_user("workload-client", client=clinic)
    subject = url("-person", screener)
    assessment = url("-assessment", screener)
    policy(admin)
    for account in (screener, admin, supervisor, portal):
        client.force_login(account)
        for denied in (subject, assessment, url("-limits")):
            assert client.get(denied).status_code == 403
    client.force_login(portal)
    for denied in (url(), url("-declaration"), url("-policy")):
        response = client.get(denied)
        assert response.status_code == 403 and "no-store" in response["Cache-Control"]
    client.force_login(reviewer)
    assert b"Correct hours" not in client.get(subject).content
    assert client.get(url("-person", portal)).status_code == 404
    assert client.post(subject, day_data()).status_code == 405
    assert client.post(url("-declaration"), day_data()).status_code == 403
    assert client.get(assessment).status_code == 200
    reviewer.user_permissions.remove(
        reviewer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    )
    response = client.post(assessment, {"reason": "Private test text"}, headers={"X-VR-Form": "1"})
    assert response.status_code == 403 and response["HX-Redirect"] == assessment
    assert b"Private test text" not in response.content
    assert not WorkloadLimit.objects.exists() and not WorkloadDay.objects.exists()


def test_day_and_limits_filters_reject_invalid_values(client, reviewer, screener):
    client.force_login(screener)
    yesterday = today() - timedelta(days=1)
    assert client.get(url(day=yesterday)).context["reading"].day == yesterday
    for query in (
        "day=2026-2-1",
        "day=2026-02-30",
        "day=3000-01-01",
        "day=",
        "view=all",
        f"day={yesterday}&day={yesterday}",
        "view=missing&view=rolling",
    ):
        assert client.get(f"{url()}?{query}").status_code == 404
    assert client.put(url("-declaration"), day_data()).status_code == 405
    client.force_login(reviewer)
    for query in ("due=no", "unassessed=", "due=yes&unassessed=yes", "due=yes&due=yes"):
        assert client.get(f"{url('-limits')}?{query}").status_code == 404


def test_due_and_unassessed_links_select_active_screeners(
    client, admin, reviewer, screener, make_user
):
    unassessed = make_user("unassessed", "cytotechnologist")
    make_user("inactive", "cytotechnologist", is_active=False)
    policy(admin, review_months=1)
    assess(reviewer, screener, assessed_on=today() - timedelta(days=50))

    client.force_login(reviewer)
    due = client.get(url("-limits", due="yes"))
    missing = client.get(url("-limits", unassessed="yes"))
    assert [row.user_id for row in due.context["reading"].rows] == [screener.pk]
    assert {row.user_id for row in missing.context["reading"].rows} == {unassessed.pk, admin.pk}
    assert url("-person", screener).encode() in due.content
    assert url("-assessment", screener).encode() in due.content


def test_both_screening_paths_use_the_workload_page_without_narrative(
    client, admin, screener, checked_direct, cyto_case, marked, offered
):
    direct_url = reverse("cytology:preparation", args=[cyto_case.pk, "slide", checked_direct.pk])
    direct_form = reverse(
        "cytology:screening-action", args=[cyto_case.pk, "slide", checked_direct.pk, "screen"]
    )
    gyn_url = reverse("cytology:gynecology", args=[marked.pk])
    gyn_form = reverse("cytology:gynecology-action", args=[marked.pk, "screen"])
    client.force_login(screener)
    for path in (direct_url, direct_form, gyn_url, gyn_form):
        response = client.get(path)
        assert (
            response.status_code == 200
            and f"{url()}?view=rolling#rolling".encode() in response.content
        )
    for path in (direct_form, gyn_form):
        assert b"Workload limits not set" in client.get(path).content

    screen_nongynecologic(screener, cyto_case, notes="Example non-gynecologic notes.")
    screen_gynecologic(screener, marked, *offered)
    policy(admin)
    response = client.get(f"{url()}?view=rolling")
    assert response.context["reading"].current.slide_count == 3
    assert b'id="rolling"' in response.content and b'id="missing-hours"' in response.content
    headings = re.findall(rb'<table[^>]*aria-labelledby="([^"]+)"', response.content)
    assert set(headings) == {
        b"slides-screened-on-this-date-heading",
        b"slides-in-24-hours-heading",
        b"days-without-hours-heading",
    }
    assert all(response.content.count(b'id="' + heading + b'"') == 1 for heading in headings)
    assert (
        cyto_case.number.encode() in response.content and marked.number.encode() in response.content
    )
    assert b"Example non-gynecologic notes." not in response.content
    assert b"assess the personal limit" in response.content
    assert (
        url("-declaration", day=today().isoformat()).replace("&", "&amp;").encode()
        in response.content
    )
    assert [(row.day, row.slide_count) for row in response.context["missing"]] == [(today(), 3)]

    client.post(url("-declaration"), day_data(hours="0"))
    assert not client.get(f"{url()}?view=missing").context["missing"]


@pytest.mark.parametrize(
    ("name", "has_subject"),
    [
        ("", False),
        ("-person", True),
        ("-limits", False),
        ("-assessment", True),
        ("-policy", False),
        ("-declaration", False),
    ],
)
def test_workload_routes_protect_error_reports(name, has_subject, screener):
    match = resolve(url(name, screener if has_subject else None))
    assert match.func.handles_patient_information
