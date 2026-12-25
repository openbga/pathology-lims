"""The Scheduled jobs page: admin only, the scheduler notices, the jobs and the email notices that
need attention. Synthetic data."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from jobs import selectors, views
from jobs.models import JobOutcome, JobState, Notice, NoticeStatus
from jobs.registry import JOBS, REPORT_READY, REPORT_READY_EVENT

from .conftest import CLOSED, DUMMY, LOCMEM, OPENED, TOPIC

pytestmark = pytest.mark.django_db

OVERVIEW = "jobs:overview"


@pytest.fixture
def admin(make_user):
    return make_user("jobs_admin", "admin", first_name="Avery", last_name="Admin")


@pytest.fixture
def signed_in(client, admin):
    client.force_login(admin)
    return client


def main(response):
    """The page's own content: <main>, without the help drawer, which documents every state."""
    content = response.content.decode()
    return content[content.index("<main") : content.index("</main>")]


def page_text(response):
    return " ".join(re.sub(r"<[^>]+>", " ", main(response)).split())


# Access ------------------------------------------------------------------------------------


def test_admin_opens_the_page(signed_in):
    response = signed_in.get(reverse(OVERVIEW))
    assert response.status_code == 200
    assert re.search(r"<h1\b[^>]*>\s*Scheduled jobs\s*</h1>", response.content.decode())


@pytest.mark.parametrize(
    "role", ["supervisor", "histotechnologist", "pathologist", "client_services"]
)
def test_other_staff_roles_are_refused(client, make_user, role):
    client.force_login(make_user(f"other_{role}", role))
    assert client.get(reverse(OVERVIEW)).status_code == 403


def test_a_portal_account_is_refused(client, clinic_portal):
    client.force_login(clinic_portal)
    assert client.get(reverse(OVERVIEW)).status_code == 403


def test_anonymous_goes_to_sign_in(client):
    response = client.get(reverse(OVERVIEW))
    assert response.status_code == 302
    assert "/accounts/login/" in response["Location"]


def test_the_admin_menu_marks_scheduled_jobs(signed_in):
    content = signed_in.get(reverse(OVERVIEW)).content.decode()
    current = re.findall(
        r'<a class="vr-navlink"[^>]*aria-current="page"[^>]*>(.*?)</a>', content, re.S
    )
    assert [" ".join(re.sub(r"<[^>]+>", " ", item).split()) for item in current] == [
        "Scheduled jobs"
    ]


# Scheduler and jobs ------------------------------------------------------------------------

NEVER = "The scheduled jobs have never run on this deployment."
STALE_NOTICE = "No scheduled job has run in the last 30 minutes."


def state(name, started, **extra):
    return JobState.objects.create(name=name, last_started_at=started, **extra)


def test_never_run_notice_and_every_job_listed(signed_in):
    text = page_text(signed_in.get(reverse(OVERVIEW)))
    assert NEVER in text and "python manage.py run_scheduled_jobs" in text
    assert STALE_NOTICE not in text
    for label in (
        "Send email notices",
        "Remove kept typing",
        "Draw rescreens",
        "Send outbound messages",
    ):
        assert label in text
    assert [job.label for job in JOBS] == [
        "Send email notices",
        "Remove kept typing",
        "Draw rescreens",
        "Send outbound messages",
    ]
    assert text.count("Never") >= len(JOBS)


def test_draw_count_is_visible_to_the_administrator(signed_in):
    state(
        "draw_rescreens",
        timezone.now(),
        last_outcome=JobOutcome.SUCCEEDED,
        last_counts={"draws": 1},
    )
    assert "1 rescreening group drawn" in page_text(signed_in.get(reverse(OVERVIEW)))


def test_stale_notice_when_no_run_in_the_last_30_minutes(signed_in):
    state(
        "send_notices",
        timezone.now() - timedelta(hours=2),
        last_outcome=JobOutcome.SUCCEEDED,
    )
    text = page_text(signed_in.get(reverse(OVERVIEW)))
    assert STALE_NOTICE in text and NEVER not in text


def test_no_notice_while_running_and_outcomes_in_words(signed_in):
    now = timezone.now()
    state(
        "send_notices",
        now,
        last_outcome=JobOutcome.SUCCEEDED,
        last_counts={"sent": 3, "retrying": 1},
    )
    state(
        "remove_kept_typing",
        now,
        last_outcome=JobOutcome.FAILED,
        last_error="OperationalError",
        consecutive_failures=2,
    )
    text = page_text(signed_in.get(reverse(OVERVIEW)))
    assert NEVER not in text and STALE_NOTICE not in text
    assert "Succeeded" in text
    assert "3 notices sent, 1 notice to retry" in text
    assert "Failed OperationalError, 2 runs in a row" in text


def test_a_running_job_is_shown_as_running(signed_in):
    state("send_notices", timezone.now(), last_outcome=JobOutcome.RUNNING)
    assert "Running" in page_text(signed_in.get(reverse(OVERVIEW)))


def test_counts_in_words():
    assert views.counts_text({}) == "Nothing to do"
    assert views.counts_text({"sent": 0}) == "Nothing to do"
    assert views.counts_text({"sent": 1, "retrying": 2}) == "1 notice sent, 2 notices to retry"
    assert views.counts_text({"kept_removed": 1}) == "1 kept copy of typing removed"
    assert views.counts_text({"kept_removed": 3, "busy": 1}) == (
        "3 kept copies of typing removed, 1 left for the next run"
    )
    assert views.counts_text({"unknown": 4}) == "Nothing to do"


# Email notices -----------------------------------------------------------------------------


def notice(clinic, recipient, **extra):
    values = {
        "recipient": recipient,
        "topic": TOPIC,
        "object_id": clinic.pk,
        "reference": clinic.account_number,
        "events": [OPENED],
        "next_attempt_at": timezone.now(),
    }
    values.update(extra)
    return Notice.objects.create(**values)


def test_event_labels_cover_every_notice_event():
    from accounts.security_notices import PRECEDENCE

    assert set(views.EVENT_LABELS) == {*PRECEDENCE, REPORT_READY_EVENT}


def test_nothing_needs_attention_is_an_empty_state(signed_in):
    text = page_text(signed_in.get(reverse(OVERVIEW)))
    assert "Nothing needs attention" in text


def test_a_failed_notice_shows_its_record_to_an_admin(
    signed_in, client_topic, clinic, clinic_portal
):
    clinic_portal.first_name, clinic_portal.last_name = "Casey", "Portal"
    clinic_portal.save()
    notice(
        clinic,
        clinic_portal,
        status=NoticeStatus.FAILED,
        attempts=8,
        last_error="SMTPRecipientsRefused",
        events=[CLOSED],
    )
    notice(clinic, clinic_portal, attempts=2, events=["authenticator_added"])
    response = signed_in.get(reverse(OVERVIEW))
    content = response.content.decode()
    text = page_text(response)
    url = reverse("clients:client-detail", args=[clinic.pk])
    assert f'href="{url}">{clinic.account_number}</a>' in content
    assert "Casey Portal" in text
    # An event the page has no words for is "Other"; the clinic's name is never shown.
    assert "Other" in text
    assert "SMTPRecipientsRefused" in text
    assert "Waiting to retry" in text and "Failed" in text
    assert "Not available to you" not in text
    assert clinic.name not in content


def test_a_notice_gets_its_record_page_only_for_a_reader_the_topic_allows(
    make_user, client_topic, clinic, clinic_portal
):
    """notices_needing_attention sets `url` from the topic's links function: the test topic gives
    the client's page to an account with a staff role and nothing to anyone else."""
    notice(clinic, clinic_portal, status=NoticeStatus.FAILED, attempts=8, last_error="OSError")
    admin = make_user("jobs_admin_two", "admin")
    rows = selectors.notices_needing_attention(admin)
    assert [row.url for row in rows] == [reverse("clients:client-detail", args=[clinic.pk])]
    rows = selectors.notices_needing_attention(clinic_portal)
    assert [row.url for row in rows] == [None]


def test_a_notice_of_a_topic_without_links_is_not_named(signed_in, clinic, clinic_portal):
    """A topic with no links function (here the test topic, not registered) is shown without its
    record or its recipient."""
    clinic_portal.first_name, clinic_portal.last_name = "Casey", "Portal"
    clinic_portal.save()
    notice(clinic, clinic_portal, status=NoticeStatus.FAILED, attempts=8, last_error="OSError")
    response = signed_in.get(reverse(OVERVIEW))
    content = response.content.decode()
    assert "Not available to you" in content
    assert clinic.account_number not in content and "Casey Portal" not in content
    assert reverse("clients:client-detail", args=[clinic.pk]) not in content


def test_counts_and_email_off(signed_in, settings, clinic, clinic_portal):
    notice(clinic, clinic_portal)
    notice(clinic, clinic_portal, attempts=1)
    notice(clinic, clinic_portal, status=NoticeStatus.FAILED, attempts=8)
    notice(clinic, clinic_portal, status=NoticeStatus.SENT, attempts=1, sent_at=timezone.now())
    settings.EMAIL_BACKEND = DUMMY
    text = page_text(signed_in.get(reverse(OVERVIEW)))
    assert "Waiting to send 2 (1 to retry)" in text
    assert "Failed 1" in text and "Sent in the last 7 days 1" in text
    assert "Not sent in the last 7 days 0" in text
    assert "Email is off on this deployment. Notices are recorded but not sent." in text
    settings.EMAIL_BACKEND = LOCMEM
    assert "Email is off" not in page_text(signed_in.get(reverse(OVERVIEW)))


def test_a_notice_about_sign_in_factors_names_no_record_and_no_account(signed_in, agent):
    """A failed notice to a person about their own sign-in factors (accounts.security_notices) is
    listed as an account notice, without a record link and without whose account it was."""
    agent.first_name, agent.last_name = "Casey", "Agent"
    agent.save()
    Notice.objects.create(
        recipient=agent,
        topic="accounts.security",
        object_id=agent.pk,
        reference="Account",
        events=["authenticator_added"],
        data={"by": "self"},
        status=NoticeStatus.FAILED,
        attempts=8,
        last_error="OSError",
        next_attempt_at=timezone.now(),
    )
    response = signed_in.get(reverse(OVERVIEW))
    text = page_text(response)
    assert "Account notice" in text and "Authenticator added" in text
    assert "Not available to you" not in text
    assert "Casey Agent" not in text and agent.username not in text


def test_a_recipient_whose_name_is_an_address_is_not_shown_as_one(make_user):
    person = make_user("someone@example.invalid", first_name="A@b", last_name="")
    assert views.recipient_label(person) == f"Account {person.pk}"
    named = make_user("plain_name", first_name="Robin", last_name="Lead")
    assert views.recipient_label(named) == "Robin Lead"


@pytest.mark.parametrize("bound", [False, True], ids=["legacy", "organization-recorded"])
def test_failed_report_notices_hide_case_and_both_kinds_of_recipient(
    signed_in, clinic_portal, clinic, bound
):
    from clients.models import ClientContact

    contact = ClientContact.objects.create(
        client=clinic, name="Results coordinator", email="contact@example.invalid"
    )
    for target in ({"contact": contact}, {"recipient": clinic_portal}):
        Notice.objects.create(
            **target,
            topic=REPORT_READY,
            report_client=clinic if bound else None,
            object_id=33,
            reference="S26-000321",
            events=[REPORT_READY_EVENT],
            status=NoticeStatus.WAITING,
            attempts=1,
            next_attempt_at=timezone.now(),
            last_error="InvalidPortalOrigin",
        )
    label = page_text(signed_in.get(reverse(OVERVIEW)))
    assert label.count("Report ready") == 2 and label.count("InvalidPortalOrigin") == 2
    assert label.count("Not available to you") == 2
    for private in (
        clinic.name,
        clinic.account_number,
        clinic_portal.username,
        contact.name,
        "example.invalid",
        "S26-000321",
    ):
        assert private not in label
