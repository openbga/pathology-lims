"""The dashboard frame (core.dashboards, core.views.dashboard): which page a person sees and may
switch to, the saved choice, the client organizations' figure and the list it opens, a section
whose query fails, ages in the laboratory's time zone and the page's own safeguards. The histology
figures are tested in histology/tests/test_dashboard.py. Synthetic data only."""

import dataclasses
import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import Group
from django.db.models import F
from django.db.models.expressions import RawSQL
from django.urls import reverse

from accounts.roles import ROLE_LABELS, ROLES
from clients.models import Client, ClientContact
from core import dashboards
from core.dashboards import waited
from core.models import UserPreference

pytestmark = pytest.mark.django_db

KEY = "organizations_without_contact"
LABEL = "Active organizations without an active contact"
CLIENT_PAGES = ("client_services",)


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


def figure(response, key=KEY):
    return next(item for item in response.context["figures"] if item["key"] == key)


def keys(response):
    return [item["key"] for item in response.context["figures"]]


def page(client, user, **params):
    client.force_login(user)
    response = client.get(reverse("dashboard"), params)
    assert response.status_code == 200
    return response


def grant(user, role):
    user.groups.add(Group.objects.get_or_create(name=role)[0])


def saved(user):
    row = UserPreference.objects.filter(user=user, key="dashboard.role").first()
    return row.value if row else None


@pytest.fixture
def organizations(db):
    """Two organizations waiting for a contact, one complete, one inactive, one only-inactive."""
    bare = Client.objects.create(name="Example Bare Clinic", account_number="BARE")
    Client.objects.create(name="Example Second Clinic")
    done = Client.objects.create(name="Example Complete Clinic")
    ClientContact.objects.create(client=done, name="Pat Example", email="pat@example.invalid")
    Client.objects.create(name="Example Closed Clinic", is_active=False)
    former = Client.objects.create(name="Example Former Contact Clinic")
    ClientContact.objects.create(
        client=former, name="Former Contact", email="former@example.invalid", is_active=False
    )
    return bare


# --- Which page ---


@pytest.mark.parametrize("role", ROLES)
def test_a_person_with_one_role_sees_that_roles_page_and_no_switch(client, staff, role):
    response = page(client, staff(f"one-{role}", role))
    assert response.context["role"] == role
    expected = ROLES if role == "admin" else (role,)  # admin also does the operational work
    assert [item["role"] for item in response.context["pages"]] == list(expected)
    body = response.content.decode()
    assert (f"Showing the {ROLE_LABELS[role]} page" in body) == (role == "admin")


def test_the_first_held_role_in_roles_order_opens_and_the_switch_offers_only_held_roles(
    client, staff
):
    user = staff("several", "histotechnologist")
    grant(user, "pathologists_assistant")
    response = page(client, user)
    assert response.context["role"] == "pathologists_assistant"  # before histotechnologist
    pages = response.context["pages"]
    assert [item["role"] for item in pages] == ["pathologists_assistant", "histotechnologist"]
    body = response.content.decode()
    for item in pages:
        assert f'href="{item["url"]}"' in body
    assert "?role=supervisor" not in body and "?role=admin" not in body
    assert saved(user) is None  # opening the page chooses nothing


def test_a_chosen_page_is_saved_and_opens_next_time(client, staff):
    user = staff("chooser", "histotechnologist")
    grant(user, "pathologists_assistant")
    response = page(client, user, role="histotechnologist")
    assert response.context["role"] == "histotechnologist"
    assert saved(user) == "histotechnologist"
    assert page(client, user).context["role"] == "histotechnologist"
    page(client, user, role="pathologists_assistant")
    assert saved(user) == "pathologists_assistant"


def test_asking_for_a_role_not_held_grants_nothing_and_saves_nothing(client, staff):
    user = staff("asker", "histotechnologist")
    for asked in ("admin", "supervisor", "pathologists_assistant", "nonsense", ""):
        response = page(client, user, role=asked)
        assert response.context["role"] == "histotechnologist"
        assert KEY not in keys(response)
        assert "cases_to_gross" not in keys(response)
    assert saved(user) is None


def test_a_saved_choice_for_a_role_since_removed_falls_back_without_an_error(client, staff):
    user = staff("removed", "histotechnologist")
    grant(user, "client_services")
    page(client, user, role="histotechnologist")
    user.groups.remove(Group.objects.get(name="histotechnologist"))
    response = page(client, user)
    assert response.context["role"] == "client_services"
    assert KEY in keys(response) and "blocks_to_cut" not in keys(response)
    assert saved(user) == "histotechnologist"  # kept: it applies again if the role comes back
    # A stored value that is not a role is ignored the same way.
    UserPreference.objects.filter(user=user, key="dashboard.role").update(value="not-a-role")
    assert page(client, user).context["role"] == "client_services"


def test_the_preference_is_not_written_through_the_preferences_endpoint(client, staff):
    user = staff("endpoint", "histotechnologist")
    client.force_login(user)
    response = client.post(
        reverse("preference"),
        data='{"key": "dashboard.role", "value": "admin"}',
        content_type="application/json",
    )
    assert response.status_code == 400
    assert saved(user) is None


def test_portal_accounts_are_redirected_to_their_home(client, client_org, portal_user):
    client.force_login(portal_user(client_org))
    response = client.get(reverse("dashboard"))
    assert response.status_code == 302 and response.url == reverse("portal:home")


def test_an_account_without_a_role_is_refused(client, db):
    from accounts.models import User

    client.force_login(User.objects.create_user("roleless", "r@example.invalid", "x-Pw-9381!"))
    assert client.get(reverse("dashboard")).status_code == 403


def test_anonymous_visitors_are_sent_to_sign_in(client, db):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 302 and reverse("account_login") in response.url


def test_the_page_is_never_stored_and_says_when_it_was_calculated(client, staff):
    response = page(client, staff("stored", "billing"))
    assert "no-store" in response["Cache-Control"]
    assert response.context["calculated_at"].tzinfo is not None
    assert b"Calculated <time" in response.content


@pytest.fixture
def billing_without_figures(monkeypatch):
    """Billing's page as it was before its own figures (cases.dashboard, Cases without a bill-to
    party; billing.dashboard, the charge figures): every role now has a figure, so a page without
    one is made for the test."""
    for key in (
        "cases_without_bill_to",
        "charge_lines_to_review",
        "ready_lines_not_exported",
        "signed_cases_without_charge",
    ):
        monkeypatch.delitem(dashboards._FIGURES, key)


def test_a_role_without_figures_says_so(client, staff, billing_without_figures):
    response = page(client, staff("nofig", "billing"))
    assert response.context["sections"] == []
    body = response.content.decode()
    assert "This page counts no work for the Billing role yet." in body
    assert response.context["recent_clients"] is None
    assert 'id="recent-heading"' not in body


# --- The client organizations' figure ---


@pytest.mark.parametrize("role", ROLES)
def test_the_organizations_figure_is_on_the_pages_that_had_it(client, staff, organizations, role):
    response = page(client, staff(f"scope-{role}", role))
    assert (KEY in keys(response)) == (role in CLIENT_PAGES)
    # Recently added organizations is on the Accessioning and client services page alone.
    assert bool(response.context["recent_clients"]) == (role in CLIENT_PAGES)


def test_count_matches_the_list_it_links_to(client, staff, organizations):
    response = page(client, staff("dash-manager", "client_services"))
    item = figure(response)
    # Two without any contact, one whose only contact is inactive; inactive organizations out.
    assert item["count"] == 3
    assert item["url"] == f"{reverse('clients:client-list')}?active=yes&contacts=none"
    assert f'href="{item["url"].replace("&", "&amp;")}"'.encode() in response.content
    target = client.get(item["url"])
    assert target.status_code == 200
    assert target.context["page_obj"].paginator.count == item["count"]
    assert {c.name for c in target.context["page_obj"]} == {
        "Example Bare Clinic",
        "Example Second Clinic",
        "Example Former Contact Clinic",
    }
    assert item["tone"] == "warning" and item["area"] == "clients"
    assert item["oldest_at"] is None and item["ahead"] is None


def test_all_clear_and_the_figure_still_shows_at_zero(client, staff, db):
    done = Client.objects.create(name="Example Complete Clinic")
    ClientContact.objects.create(client=done, name="Pat Example", email="pat@example.invalid")
    response = page(client, staff("dash-empty", "client_services"))
    work, at_risk = response.context["sections"]
    assert work["clear"] is True
    assert at_risk["key"] == "at_risk" and at_risk["clear"] is True
    assert b"No work is waiting right now." in response.content
    assert figure(response)["count"] == 0
    assert b'aria-label="Work: Clients"' in response.content


def test_recent_organizations_panel_shows_the_newest_first_and_links_to_each(client, staff, db):
    for number in range(10):
        Client.objects.create(name=f"Example Clinic {number:02}", account_number=f"EX{number:02}")
    newest = Client.objects.get(name="Example Clinic 09")
    response = page(client, staff("dash-recent", "client_services"))
    recent = list(response.context["recent_clients"])
    assert len(recent) == 8 and recent[0] == newest
    assert [c.name for c in recent] == [f"Example Clinic {n:02}" for n in range(9, 1, -1)]
    html = response.content.decode()
    assert f'href="{reverse("clients:client-detail", args=[newest.pk])}"' in html
    assert "Example Clinic 01" not in html and "Example Clinic 00" not in html
    create = f'href="{reverse("clients:client-create")}"'.encode()
    assert create in response.content
    technologist = page(client, staff("dash-recent-tech", "histotechnologist"))
    assert create not in technologist.content  # neither the panel nor the button there


def test_recent_panel_offers_creation_to_managers_and_an_empty_state(client, staff, db):
    response = page(client, staff("dash-new", "client_services"))
    assert not response.context["recent_clients"]
    assert b"No client organizations yet" in response.content
    assert f'href="{reverse("clients:client-create")}"'.encode() in response.content


def test_a_page_runs_as_many_queries_for_one_organization_as_for_forty(
    client, staff, django_assert_num_queries
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    Client.objects.create(name="Example Clinic first")
    client.force_login(staff("dash-bound", "client_services"))
    client.get(reverse("dashboard"))  # warm content-type/permission caches
    with CaptureQueriesContext(connection) as one:
        client.get(reverse("dashboard"))
    Client.objects.bulk_create(Client(name=f"Example Clinic {n:03}") for n in range(39))
    with CaptureQueriesContext(connection) as forty:
        response = client.get(reverse("dashboard"))
    assert len(one.captured_queries) == len(forty.captured_queries)
    assert figure(response)["count"] == 40  # one aggregate counts every row, not just a page
    assert len(response.context["recent_clients"]) == 8


# --- A section that fails ---


@pytest.mark.parametrize("params", [{}, {"role": "client_services"}], ids=["default", "chosen"])
def test_a_failing_section_shows_its_error_alone_and_logs_no_record_content(
    client, staff, organizations, monkeypatch, caplog, params
):
    """A query error in one figure is caught in its own savepoint: its section says it could not
    be calculated, the other sections are worked out in the same reading, and the log names the
    figure and the kind of error only."""
    original = dashboards._FIGURES[KEY]

    def failing(reading):
        # A real database error, after the reading has started: division by zero in the query.
        return (
            original.rows(reading)
            .annotate(boom=RawSQL("1 / (0 * %s)", ("Example Bare Clinic",)))
            .filter(boom=F("pk"))
        )

    broken = dataclasses.replace(original, key="broken", section=dashboards.AT_RISK, rows=failing)
    monkeypatch.setitem(dashboards._FIGURES, "broken", broken)
    caplog.set_level(logging.ERROR, logger="core.dashboards")
    response = page(client, staff("failing", "client_services"), **params)
    work, at_risk = response.context["sections"]
    assert (work["key"], work["failed"]) == ("work", False)
    assert figure(response)["count"] == 3  # worked out after the failure, in the same reading
    assert (at_risk["key"], at_risk["failed"], at_risk["figures"]) == ("at_risk", True, [])
    assert b"This section could not be calculated just now." in response.content
    (record,) = [r for r in caplog.records if "dashboard.figure_failed" in r.getMessage()]
    message = record.getMessage()
    # A requested role is resolved to the page's registered name before logging.
    (role,) = dashboards.pages_for({"client_services"})
    assert record.args[0] is role
    assert "role=client_services" in message
    assert "figure=broken" in message and "section=at_risk" in message
    assert "Example" not in message and "1 / (0" not in message
    assert record.exc_info is None


def test_a_visibility_query_failure_stays_with_its_section(
    client, staff, organizations, monkeypatch, caplog
):
    from django.db import connection

    def broken_visibility(reading):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 / (0 * length(%s))", ["Example Bare Clinic"])

    broken = dataclasses.replace(
        dashboards._FIGURES[KEY], key="broken", section=dashboards.AT_RISK, shown=broken_visibility
    )
    monkeypatch.setitem(dashboards._FIGURES, "broken", broken)
    caplog.set_level(logging.ERROR, logger="core.dashboards")
    response = page(client, staff("visibility", "client_services"))
    work, at_risk = response.context["sections"]
    assert work["clear"] is False and not work["failed"]
    assert figure(response)["count"] == 3
    assert at_risk["failed"] and not at_risk["figures"]
    (record,) = [r for r in caplog.records if "dashboard.figure_failed" in r.getMessage()]
    assert "figure=broken" in record.getMessage() and "Example" not in record.getMessage()
    assert record.exc_info is None


def test_only_absences_with_an_explanation_reach_queue_definitions(client, staff, monkeypatch):
    hidden = dataclasses.replace(
        dashboards._FIGURES[KEY], key="hidden", label="Private work", shown=lambda reading: False
    )
    missing = dataclasses.replace(
        hidden, key="missing", label="Work pending setup", absent="Set the threshold."
    )
    monkeypatch.setitem(dashboards._FIGURES, "hidden", hidden)
    monkeypatch.setitem(dashboards._FIGURES, "missing", missing)
    response = page(client, staff("no-visibility", "client_services"))
    assert {"hidden", "missing"}.isdisjoint(keys(response))
    assert all(item["key"] != "hidden" for item in response.context["absent"])
    assert {
        "key": missing.key,
        "label": missing.label,
        "absent": missing.absent,
    } in response.context["absent"]
    assert b"Private work" not in response.content
    assert b"Work pending setup" in response.content and b"Set the threshold." in response.content


# --- Ages in the laboratory's time zone ---


@pytest.mark.parametrize(
    ("now", "moment", "words"),
    [
        # around the laboratory's midnight (America/New_York in the test settings)
        ("2026-12-11T00:30", "2026-12-10T23:50", "under 1 hour"),
        ("2026-12-11T00:30", "2026-12-10T22:30", "2 hours"),
        ("2026-12-11T00:30", "2026-12-10T01:30", "23 hours"),
        ("2026-12-11T00:30", "2026-12-10T00:30", "1 day"),
        ("2026-12-11T23:30", "2026-12-10T00:30", "1 day"),
        ("2026-12-12T00:30", "2026-12-10T23:30", "2 days"),
        ("2026-12-11T09:00", "2026-12-11T08:00", "1 hour"),
    ],
)
def test_ages_are_hours_under_a_day_then_calendar_days_of_the_laboratory(
    settings, now, moment, words
):
    zone = ZoneInfo(settings.TIME_ZONE)

    def local(text):
        return datetime.fromisoformat(text).replace(tzinfo=zone).astimezone(UTC)

    assert waited(local(moment), local(now)) == words
    assert waited(None, local(now)) is None


@pytest.mark.parametrize("hour", [1, 23])
def test_ages_with_the_clock_at_01_30_and_23_30_utc(settings, hour):
    """The days counted are the laboratory's, whatever the UTC date."""
    from cases.days import laboratory_date

    now = datetime(2026, 12, 11, hour, 30, tzinfo=UTC)
    moment = now - timedelta(hours=30)
    days = (laboratory_date(now) - laboratory_date(moment)).days
    assert waited(moment, now) == f"{days} day{'s' if days != 1 else ''}"


def test_times_are_written_in_the_laboratory_zone_whatever_zone_is_active(settings):
    from django.utils import timezone

    from core.dashboards import laboratory_time

    moment = datetime(2026, 12, 11, 3, 30, tzinfo=UTC)
    with timezone.override("Asia/Tokyo"):
        written = laboratory_time(moment)
    local = moment.astimezone(ZoneInfo(settings.TIME_ZONE))
    assert written == local.strftime("%Y-%m-%d %H:%M %Z")
    assert laboratory_time(None) == ""


# --- Which page opens when several roles are held ---


@pytest.mark.parametrize(
    ("roles", "opens"),
    [
        # Cytotechnologist comes first in ROLES and now has a figure.
        (("cytotechnologist", "client_services"), "cytotechnologist"),
        (("billing", "histotechnologist"), "histotechnologist"),
        # Nobody's page counts work: the first held role's page says so.
        (("billing",), "billing"),
        (("cytotechnologist", "billing"), "cytotechnologist"),
    ],
)
def test_the_default_page_is_the_first_held_role_whose_page_has_a_figure(
    client, staff, roles, opens, billing_without_figures
):
    user = staff(f"default-{'-'.join(roles)}", roles[0])
    for role in roles[1:]:
        grant(user, role)
    response = page(client, user)
    assert response.context["role"] == opens
    # The switch still lists every held role, in ROLES order.
    assert [item["role"] for item in response.context["pages"]] == [
        role for role in ROLES if role in roles
    ]
    if opens == "billing":
        assert b"This page counts no work for the" in response.content
    if opens == "cytotechnologist":
        assert keys(response) == [
            "nongyn_to_screen",
            "gynecology_to_screen",
            "my_workload_missing_days",
        ]


def test_a_figure_absent_for_its_threshold_still_gives_its_role_a_page(client, staff, db):
    """The Pathologists' assistant's figures are defined even while the fixative limit is unset:
    that page opens ahead of billing, which has none."""
    user = staff("default-absent", "billing")
    grant(user, "pathologists_assistant")
    assert page(client, user).context["role"] == "pathologists_assistant"


def test_a_saved_choice_wins_over_the_default_page(client, staff):
    user = staff("default-saved", "cytotechnologist")
    grant(user, "client_services")
    assert page(client, user, role="client_services").context["role"] == "client_services"
    assert page(client, user).context["role"] == "client_services"
    assert page(client, user, role="cytotechnologist").context["role"] == "cytotechnologist"
    response = page(client, user)
    assert response.context["role"] == "cytotechnologist"
    assert keys(response) == [
        "nongyn_to_screen",
        "gynecology_to_screen",
        "my_workload_missing_days",
    ]


def test_rescreening_figures_are_available_to_each_staff_role_with_its_own_grant():
    expected = {
        "negative_to_rescreen": ("Negative cases to rescreen", "screening", "waiting"),
        "rescreens_changed_category": (
            "Rescreens that changed the category",
            "cytology_supervision",
            "changed",
        ),
    }
    for role in ROLES:
        registered = {
            item.key: item
            for item in dashboards.figures_for(role)
            if item.url == "cytology:rescreening"
        }
        assert set(registered) == set(expected)
        for key, (label, area, queue) in expected.items():
            item = registered[key]
            assert (item.label, item.section, item.area) == (label, dashboards.WORK, area)
            assert item.params == {"queue": queue}
            assert item.oldest is not None
