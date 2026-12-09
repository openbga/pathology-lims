"""Scheduled jobs in the browser: the administrator opens it from the Setup menu, reads each job
before and after a run, and reads the page at a phone width without sideways scrolling."""

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

JOBS = ("Send email notices", "Remove kept typing")


def test_admin_opens_the_page_and_reads_the_jobs_before_and_after_a_run(page: Page, sign_in_as):
    from django.core.management import call_command

    sign_in_as("admin")
    page.locator("#vr-nav").get_by_role("link", name="Scheduled jobs", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Scheduled jobs")
    main = page.get_by_role("main")
    expect(main).to_contain_text("The scheduled jobs have never run on this deployment.")
    jobs = page.get_by_role("table", name="Jobs")
    for job in JOBS:
        row = jobs.get_by_role("row").filter(has_text=job)
        expect(row).to_contain_text("Never")
    expect(main).to_contain_text("Nothing needs attention")

    call_command("run_scheduled_jobs", verbosity=0)
    page.reload()
    expect(main).not_to_contain_text("The scheduled jobs have never run on this deployment.")
    for job in JOBS:
        row = jobs.get_by_role("row").filter(has_text=job)
        expect(row).to_contain_text("Succeeded")
        expect(row).not_to_contain_text("Never")
    assert page.console_errors == []


@pytest.mark.parametrize("role", ["supervisor", "histotechnologist", "client_services"])
def test_only_the_admin_role_may_open_it(page: Page, sign_in_as, role):
    sign_in_as(role)
    assert page.goto("/lab/scheduled-jobs/").status == 403
    expect(page.locator("#vr-nav").get_by_role("link", name="Scheduled jobs")).to_have_count(0)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_page_fits_a_phone(page: Page, sign_in_as, theme):
    from django.utils import timezone

    from accounts.models import User
    from accounts.security_notices import REFERENCE, TOPIC
    from jobs.models import Notice, NoticeStatus

    admin = User.objects.get(username="demo_admin")
    Notice.objects.create(
        recipient=admin,
        topic=TOPIC,
        object_id=admin.pk,
        reference=REFERENCE,
        events=["authenticator_removed"],
        status=NoticeStatus.FAILED,
        attempts=8,
        last_error="SMTPServerDisconnected",
        next_attempt_at=timezone.now(),
    )
    page.set_viewport_size({"width": 360, "height": 780})
    page.emulate_media(color_scheme=theme)
    sign_in_as("admin")
    page.goto("/lab/scheduled-jobs/")
    expect(page.get_by_role("heading", level=1)).to_have_text("Scheduled jobs")
    table = page.get_by_role("table", name="Notices that need attention")
    expect(table).to_contain_text("Account notice")
    expect(table).to_contain_text("Authenticator removed")
    expect(table).to_contain_text("Failed")
    expect(table).to_contain_text("SMTPServerDisconnected")
    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 0, f"page scrolls sideways by {overflow}px"
    assert page.console_errors == []
