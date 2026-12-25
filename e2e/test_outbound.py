"""Export targets and outbound messages in the browser: an administrator adds a target, a signed
report is queued for it, fails while its folder is missing, is resent with a reason and reaches the
folder. On a phone (dark) and a desktop (light). Synthetic data only."""

import json
import os
import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import check_direct_form_dialog, contrast_failures, field, sign_in, theme_samples
from playwright.sync_api import Page, expect
from test_amendment_categories import read_help
from test_panel_spacing import CHECK
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

OUTBOUND_DIALOGS = {"outbound:target-create", "outbound:target-edit", "outbound:resend"}
NAME = "Invented interface engine"
FOLDER = "invented-engine"


def fits(page: Page, view: View, name: str):
    problems = []
    if folder := os.environ.get("OUTBOUND_SHOTS"):
        shot = f"{folder}/{name.replace(' ', '-')}-{'phone' if view.phone else 'desktop'}.png"
        page.screenshot(path=shot, full_page=True, animations="disabled")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), name
    if view.phone:
        check(page, name, problems)
    samples = theme_samples(page)
    assert samples["scheme"] == view.theme
    problems.extend(contrast_failures(samples))
    problems.extend(page.evaluate(CHECK)["problems"])
    assert not problems, problems


def sign_a_report(demo):
    from accounts.models import User
    from cases.seed import demo_cases
    from reports.models import ReportVersion
    from reports.tests.conftest import sign

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    sign(User.objects.get(username="demo_pathologist"), case, password=demo.password)
    return ReportVersion.objects.get(number=f"{case.number}-R1")


def deliver(times=1):
    """Run the scheduled job, each time when the next attempt is due."""
    from datetime import timedelta

    from django.utils import timezone

    from outbound import outbox

    for attempt in range(times):
        outbox.deliver_due(now=timezone.now() + timedelta(days=attempt))


def test_a_signed_report_fails_is_resent_and_reaches_the_folder(
    page: Page, view: View, demo, settings, tmp_path
):
    from jobs.outbox import MAX_ATTEMPTS

    settings.OUTBOUND_ROOT = str(tmp_path)
    (tmp_path / "demonstration").mkdir()  # the seeded target's folder

    sign_in(page, "demo_admin", demo.password)
    page.goto(reverse("outbound:messages"))
    expect(page.get_by_text("No outbound messages yet")).to_be_visible()
    fits(page, view, "no messages")
    page.get_by_role("main").get_by_role("link", name="Export targets").first.click()
    expect(page.get_by_role("heading", level=1, name="Export targets")).to_be_visible()
    read_help(page, page, "Export targets", "Add a target")
    page.get_by_role("link", name="New export target").first.click()
    form = page.get_by_role("dialog", name="New export target")
    field(form, "Name").fill(NAME)
    field(form, "Folder").fill("../elsewhere")
    fits(page, view, "new target")
    form.get_by_role("button", name="Create export target").click()
    expect(form.get_by_text(re.compile("lower-case letters")).first).to_be_visible()
    expect(field(form, "Name")).to_have_value(NAME)
    field(form, "Folder").fill(FOLDER)
    form.get_by_role("button", name="Create export target").click()
    row = page.get_by_role("row").filter(has_text=NAME)
    expect(row).to_contain_text("Not found")
    fits(page, view, "targets")

    version = sign_a_report(demo)
    deliver(times=MAX_ATTEMPTS)
    assert (tmp_path / "demonstration" / f"{version.number}.json").is_file()

    page.goto(reverse("dashboard"))
    page.get_by_role("link", name=re.compile("Outbound messages that failed")).click()
    expect(page).to_have_url(re.compile(r"/outbound/\?status=failed"))
    rows = page.get_by_role("table").get_by_role("row").filter(has_text=version.number)
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text(NAME)
    fits(page, view, "failed messages")
    rows.get_by_role("link", name=version.number).click()
    expect(page.get_by_text("NoFolder")).to_be_visible()
    fits(page, view, "failed message")
    read_help(page, page, "Outbound message", "Resend a message")

    (tmp_path / FOLDER).mkdir()
    page.get_by_role("link", name="Resend message").click()
    form = page.get_by_role("dialog", name="Resend message")
    field(form, "Reason for resending").fill("The folder was missing.")
    fits(page, view, "resend")
    form.get_by_role("button", name="Resend message").click()
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("The folder was missing.")).to_be_visible()
    expect(page.get_by_text("Waiting to send").first).to_be_visible()
    deliver()
    page.reload()
    expect(page.get_by_role("link", name="Resend message")).to_be_visible()
    fits(page, view, "sent message")
    copy = json.loads((tmp_path / FOLDER / f"{version.number}.json").read_text())
    assert copy["format"] == "pl.report-data/1"

    page.goto(reverse("outbound:messages"))
    expect(page.get_by_text("Resent later")).to_be_visible()
    fits(page, view, "messages")
    assert page.console_errors == []


def test_every_form_opens_as_a_dialog_and_cancel_returns(page: Page, demo, settings, tmp_path):
    from outbound.models import ExportTarget, OutboundMessage

    settings.OUTBOUND_ROOT = str(tmp_path)
    (tmp_path / "demonstration").mkdir()
    target = ExportTarget.objects.get()
    sign_a_report(demo)
    deliver()
    message = OutboundMessage.objects.get()
    sign_in(page, "demo_admin", demo.password)
    targets = reverse("outbound:targets")
    forms = (
        ("target-create", [], "New export target", "Create export target", targets),
        ("target-edit", [target.pk], "Edit export target", "Save changes", targets),
        (
            "resend",
            [message.pk],
            "Resend message",
            "Resend message",
            reverse("outbound:message", args=[message.pk]),
        ),
    )
    assert {f"outbound:{name}" for name, *_ in forms} == OUTBOUND_DIALOGS
    for name, args, title, primary, destination in forms:
        path = reverse(f"outbound:{name}", args=args)
        check_direct_form_dialog(page, path, title=title, destination=destination, primary=primary)
    assert page.console_errors == []
