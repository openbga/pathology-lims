"""The Administrator's figures (core.admin_dashboard): scheduled jobs and email notices needing
attention, accounts without a required second factor and laboratory certificates to renew. Each
counts what the page it opens shows, on the admin role's page alone, with as many queries for 40
records as for one, and names nobody. Synthetic data only."""

from datetime import UTC, timedelta

import pytest
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.roles import ROLES
from cases.days import laboratory_date
from core import second_factor
from core.due import due_state
from core.models import Lab, LabCertificate
from jobs.models import JobOutcome, JobState, Notice, NoticeStatus
from jobs.selectors import ATTENTION_LIMIT

pytestmark = pytest.mark.django_db

PASSWORD = "test-password-729!"
JOBS = "jobs_needing_attention"
NOTICES = "notices_needing_attention"
SECOND_FACTOR = "accounts_without_second_factor"
CERTIFICATES = "certificates_to_renew"
KEYS = {JOBS, NOTICES, SECOND_FACTOR, CERTIFICATES}


def recent(hour, minute=30):
    """The latest HH:MM UTC at least an hour before the test run's clock (timezone.now: the real
    clock, or the one the 01:30 and 23:30 UTC runs pin). Pinned there, the signed-in session is
    never older than its idle limit and every record is made relative to the pinned moment, so
    the tests mean the same whatever day they run (sibling rule 15)."""
    base = timezone.now() - timedelta(hours=1)
    moment = base.astimezone(UTC).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return moment if moment <= base else moment - timedelta(days=1)


def late():
    """The latest 23:30 of the laboratory's own day (its zone, cases.days) at least two hours
    before the test run's clock, as an instant: just before the laboratory's midnight in winter
    and summer time alike, whatever day the tests run. Worked out when a test starts."""
    from cases.days import laboratory_zone

    local = (timezone.now() - timedelta(hours=2)).astimezone(laboratory_zone())
    moment = local.replace(hour=23, minute=30, second=0, microsecond=0)
    if moment > local:
        moment -= timedelta(days=1)
    return moment.astimezone(UTC)


# The moments the certificates test pins, by name; each worked out when the test starts.
MOMENTS = {
    "after-utc-midnight": lambda: recent(1),
    "before-utc-midnight": lambda: recent(23),
    "before-lab-midnight": late,  # the laboratory's date is a day behind UTC's
    "after-lab-midnight": lambda: late() + timedelta(hours=1),
}


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def lab(db):
    return Lab.objects.create(name="Example Reference Laboratory")


def make_user(name, *roles, **extra):
    user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
    for role in roles:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def admin(db):
    return make_user("dash_admin", "admin")


@pytest.fixture
def signed_in(client, admin, lab):
    client.force_login(admin)
    return client


def pin(monkeypatch, moment):
    monkeypatch.setattr(timezone, "now", lambda: moment)


def dashboard(client, **params):
    response = client.get(reverse("dashboard"), params)
    assert response.status_code == 200
    return response


def figures(response):
    return {item["key"]: item for item in response.context["figures"]}


def opened(client, item):
    """The page a figure opens, rendered for the same reader."""
    response = client.get(item["url"])
    assert response.status_code == 200
    return response


# --- Where the figures are -----------------------------------------------------------------------


def test_the_admin_page_shows_the_four_figures_under_at_risk(signed_in):
    response = dashboard(signed_in)
    assert response.context["role"] == "admin"
    shown = figures(response)
    assert KEYS <= set(shown)
    (at_risk,) = [s for s in response.context["sections"] if s["key"] == "at_risk"]
    assert KEYS <= {item["key"] for item in at_risk["figures"]}
    assert {shown[key]["area"] for key in KEYS} == {"jobs", "security", "laboratory"}
    assert all(shown[key]["tone"] == "warning" for key in KEYS)
    assert shown[JOBS]["url"] == reverse("jobs:overview")
    assert shown[NOTICES]["url"] == f"{reverse('jobs:overview')}#notices-heading"
    assert shown[SECOND_FACTOR]["url"] == f"{reverse('security-settings')}#second-factor-heading"
    assert shown[CERTIFICATES]["url"] == f"{reverse('lab-profile')}#certificates-heading"
    body = response.content.decode()
    for key in KEYS:
        assert f'href="{shown[key]["url"]}"' in body


@pytest.mark.parametrize("role", [role for role in ROLES if role != "admin"])
def test_no_other_roles_page_has_them_and_asking_for_the_admin_page_grants_nothing(
    client, lab, role
):
    client.force_login(make_user(f"other_{role}", role))
    for params in ({}, {"role": "admin"}):
        response = dashboard(client, **params)
        assert response.context["role"] == role
        assert not KEYS & set(figures(response))


@pytest.mark.parametrize("role", [role for role in ROLES if role != "admin"])
def test_an_administrator_on_another_roles_page_does_not_see_them(signed_in, role):
    response = dashboard(signed_in, role=role)
    assert response.context["role"] == role
    assert not KEYS & set(figures(response))


def test_the_certificates_figure_is_absent_before_the_laboratory_is_set_up(client, admin):
    client.force_login(admin)
    response = dashboard(client)
    assert CERTIFICATES not in figures(response)
    assert CERTIFICATES in {item["key"] for item in response.context["absent"]}
    assert {JOBS, NOTICES, SECOND_FACTOR} <= set(figures(response))


# --- Scheduled jobs ------------------------------------------------------------------------------


def state(name, started, outcome):
    return JobState.objects.create(name=name, last_started_at=started, last_outcome=outcome)


def jobs_page_count(response):
    """What the Scheduled jobs page shows as needing attention: its failed jobs, and its notice
    that the scheduler has never run or is not running."""
    failed = sum(job["outcome"] == "Failed" for job in response.context["jobs"])
    return failed + (response.context["scheduler"] in ("never", "stale"))


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ({}, 1),  # never run: the scheduler itself
        ({"send_notices": (120, JobOutcome.SUCCEEDED)}, 1),  # stale
        ({"send_notices": (31, JobOutcome.SUCCEEDED)}, 1),  # just past the interval
        ({"send_notices": (29, JobOutcome.SUCCEEDED)}, 0),  # running
        (
            {
                "send_notices": (5, JobOutcome.SUCCEEDED),
                "remove_kept_typing": (5, JobOutcome.FAILED),
            },
            1,
        ),
        (
            {
                "send_notices": (120, JobOutcome.FAILED),
                "remove_kept_typing": (120, JobOutcome.FAILED),
            },
            3,  # two failed and the scheduler stale
        ),
        ({"send_notices": (1, JobOutcome.RUNNING)}, 0),
    ],
)
def test_jobs_figure_counts_what_the_scheduled_jobs_page_shows(
    signed_in, monkeypatch, runs, expected
):
    moment = late()
    pin(monkeypatch, moment)
    for name, (minutes, outcome) in runs.items():
        state(name, moment - timedelta(minutes=minutes), outcome)
    item = figures(dashboard(signed_in))[JOBS]
    assert item["count"] == expected
    assert jobs_page_count(opened(signed_in, item)) == expected


# --- Email notices -------------------------------------------------------------------------------


def notices(recipient, count, **values):
    Notice.objects.bulk_create(
        Notice(
            recipient=recipient,
            topic="accounts.security",
            object_id=recipient.pk,
            reference="",
            events=["authenticator_added"],
            next_attempt_at=timezone.now(),
            **values,
        )
        for _ in range(count)
    )


@pytest.fixture
def recipient(db):
    return make_user(
        "robin_noticeperson", "histotechnologist", first_name="Robin", last_name="Noticeperson"
    )  # its address: robin_noticeperson@example.invalid


def test_notices_figure_counts_every_notice_the_page_would_list_beyond_its_limit(
    signed_in, recipient
):
    notices(recipient, ATTENTION_LIMIT + 5, status=NoticeStatus.FAILED, attempts=3)
    notices(recipient, 4, status=NoticeStatus.WAITING, attempts=1)  # waiting to be retried
    notices(recipient, 6, status=NoticeStatus.WAITING, attempts=0)  # not tried yet: no
    notices(recipient, 2, status=NoticeStatus.SENT, attempts=1, sent_at=timezone.now())
    notices(recipient, 2, status=NoticeStatus.NOT_SENT, not_sent_reason="no_longer_applies")
    expected = ATTENTION_LIMIT + 5 + 4
    response = dashboard(signed_in)
    item = figures(response)[NOTICES]
    assert item["count"] == expected
    page = opened(signed_in, item)
    counts = page.context["counts"]
    assert counts["failed"] + counts["retrying"] == expected
    assert len(page.context["notices"]) == ATTENTION_LIMIT  # the page lists the newest only
    assert 'id="notices-heading"' in page.content.decode()
    body = response.content.decode()
    for detail in ("Robin", "Noticeperson", "robin_noticeperson", "@example.invalid"):
        assert detail not in body


def test_no_notice_needing_attention_is_zero(signed_in, recipient):
    notices(recipient, 2, status=NoticeStatus.WAITING, attempts=0)
    item = figures(dashboard(signed_in))[NOTICES]
    assert item["count"] == 0
    assert opened(signed_in, item).context["notices"] == []


# --- Second sign-in factor -----------------------------------------------------------------------


def test_second_factor_figure_counts_what_security_settings_shows(signed_in, admin):
    second_factor.save_rule(
        actor=admin, new={"roles": ["histotechnologist"]}, expected_revision=0, reason="Policy."
    )
    TOTP.activate(make_user("with_app", "histotechnologist"), generate_totp_secret())
    RecoveryCodes.activate(make_user("codes_only", "histotechnologist"))  # not a second factor
    make_user("without_one", "histotechnologist", first_name="Quinn", last_name="Unenrolled")
    make_user("inactive_one", "histotechnologist", is_active=False)
    make_user("not_covered", "client_services")
    response = dashboard(signed_in)
    item = figures(response)[SECOND_FACTOR]
    # codes_only, without_one and the administrator (the admin role does every role's work).
    assert item["count"] == 3 == second_factor.counts()[1]
    page = opened(signed_in, item)
    assert page.context["second_factor_missing"] == item["count"]
    assert f"without one yet: {item['count']}." in page.content.decode()
    assert 'id="second-factor-heading"' in page.content.decode()
    body = response.content.decode()
    for detail in ("Quinn", "Unenrolled", "without_one", "codes_only"):
        assert detail not in body


def test_second_factor_figure_is_zero_until_a_rule_is_saved(signed_in):
    make_user("no_rule", "histotechnologist")
    item = figures(dashboard(signed_in))[SECOND_FACTOR]
    assert item["count"] == 0
    assert opened(signed_in, item).context["second_factor_missing"] == 0


# --- Certificates --------------------------------------------------------------------------------


def certificates(today):
    """One of each kind, on the laboratory's date `today`: the first four are to renew."""
    dated = {
        "EXPIRED": today - timedelta(days=1),
        "DUE-TODAY": today,
        "DUE-SOON": today + timedelta(days=10),
        "AT-30-DAYS": today + timedelta(days=30),
        "AT-31-DAYS": today + timedelta(days=31),
        "LATER": today + timedelta(days=400),
        "NO-DATE": None,
    }
    LabCertificate.objects.bulk_create(
        LabCertificate(authority="Example Accreditor", number=number, valid_until=until)
        for number, until in dated.items()
    )


def profile_count(response, today):
    """The certificates the laboratory profile lists that the due rule calls overdue or due within
    30 days on the laboratory's date."""
    return sum(
        row.valid_until is not None
        and due_state(row.valid_until, today=today)[0] in ("overdue", "soon")
        for row in response.context["certificates"]
    )


@pytest.mark.parametrize("moment_name", list(MOMENTS))
def test_certificates_figure_counts_by_the_due_rule_on_the_laboratorys_date(
    signed_in, monkeypatch, settings, moment_name
):
    settings.TIME_ZONE = "America/New_York"
    moment = MOMENTS[moment_name]()  # after the zone is set: late() reads it
    pin(monkeypatch, moment)
    today = laboratory_date(moment)
    certificates(today)
    item = figures(dashboard(signed_in))[CERTIFICATES]
    assert item["count"] == 4
    page = opened(signed_in, item)
    assert profile_count(page, today) == item["count"]
    states = {row.number: row.state for row in page.context["certificates"]}
    assert states["EXPIRED"] == "expired" and states["DUE-TODAY"] == "current"
    assert 'id="certificates-heading"' in page.content.decode()


def test_certificates_figure_is_zero_when_none_is_due(signed_in):
    today = laboratory_date(timezone.now())
    LabCertificate.objects.create(authority="Example Accreditor", number="NO-DATE")
    LabCertificate.objects.create(
        authority="Example Accreditor", number="LATER", valid_until=today + timedelta(days=90)
    )
    assert figures(dashboard(signed_in))[CERTIFICATES]["count"] == 0


# --- Queries -------------------------------------------------------------------------------------


def test_the_admin_page_runs_as_many_queries_with_one_record_as_with_forty(signed_in, recipient):
    today = laboratory_date(timezone.now())

    def add(count):
        notices(recipient, count, status=NoticeStatus.FAILED, attempts=1)
        LabCertificate.objects.bulk_create(
            LabCertificate(authority="Example Accreditor", number=f"N{n}", valid_until=today)
            for n in range(count)
        )

    add(1)
    dashboard(signed_in)  # warm content-type and permission caches
    with CaptureQueriesContext(connection) as one:
        dashboard(signed_in)
    add(39)
    with CaptureQueriesContext(connection) as forty:
        response = dashboard(signed_in)
    assert len(one.captured_queries) == len(forty.captured_queries)
    shown = figures(response)
    assert shown[NOTICES]["count"] == 40 and shown[CERTIFICATES]["count"] == 40
