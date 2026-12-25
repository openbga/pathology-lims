"""Reportable tumors in the browser: a supervisor adds a registry's list and its rules, a signed
report that matches waits in the queue and on the dashboard, and a pathologist records its outcome
and takes it back. On a phone (dark) and a desktop (light). Synthetic data only."""

import os
import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import (
    check_direct_form_dialog,
    contrast_failures,
    field,
    native_select,
    sign_in,
    theme_samples,
)
from playwright.sync_api import Page, expect
from test_amendment_categories import read_help
from test_outbound import sign_a_report
from test_panel_spacing import CHECK
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

REPORTABLE_DIALOGS = {
    "reportable:reported",
    "reportable:not-reportable",
    "reportable:return",
    "reportable:list-create",
    "reportable:list-edit",
    "reportable:rules-add",
    "reportable:rule-retire",
}
REGISTRY = "Invented state tumor registry"
SEEDED = "Demonstration tumor registry"


def fits(page: Page, view: View, name: str):
    problems = []
    if folder := os.environ.get("REPORTABLE_SHOTS"):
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


def test_a_list_is_kept_and_a_matching_report_gets_its_outcome(page: Page, view: View, demo):
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("reportable:queue"))
    expect(page.get_by_text("No cases to report")).to_be_visible()
    fits(page, view, "empty queue")
    page.get_by_role("main").get_by_role("link", name="Reportable tumor lists").click()
    expect(page.get_by_role("heading", level=1, name="Reportable tumor lists")).to_be_visible()
    read_help(page, page, "Reportable tumor lists", "Add a list")
    page.get_by_role("link", name="New list").first.click()
    form = page.get_by_role("dialog", name="New list")
    field(form, "Registry").fill(REGISTRY)
    form.get_by_role("button", name="Create list").click()
    expect(field(form, "Registry")).to_have_value(REGISTRY)
    field(form, "Source of the list").fill("Invented list, edition 1")
    fits(page, view, "new list")
    form.get_by_role("button", name="Create list").click()
    expect(page.get_by_role("heading", level=1, name=REGISTRY)).to_be_visible()
    expect(page.get_by_text("No rules yet")).to_be_visible()

    page.get_by_role("link", name="Add rules").first.click()
    form = page.get_by_role("dialog", name="Add rules")
    native_select(field(form, "Matches")).select_option(
        label="Diagnosis text that contains", force=True
    )
    field(form, "Codes or text").fill("keratosis\nab")
    form.get_by_role("button", name="Add rules").click()
    expect(form.get_by_text("Give at least 3 characters on each line.").first).to_be_visible()
    field(form, "Codes or text").fill("keratosis\nmelanoma")
    fits(page, view, "add rules")
    form.get_by_role("button", name="Add rules").click()
    rules = page.get_by_role("table")
    expect(rules.get_by_role("row").filter(has_text="keratosis")).to_be_visible()
    fits(page, view, "list with rules")
    rules.get_by_role("link", name="Retire melanoma").click()
    form = page.get_by_role("dialog", name="Retire rule")
    field(form, "Reason for retiring").fill("Not on this registry's list.")
    fits(page, view, "retire rule")
    form.get_by_role("button", name="Retire rule").click()
    expect(rules.get_by_role("row").filter(has_text="melanoma")).to_contain_text("Retired")
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Not on this registry's list.")).to_be_visible()

    version = sign_a_report(demo)
    page.goto(reverse("dashboard"))
    page.get_by_role("link", name=re.compile("Reportable cases to report")).click()
    expect(page).to_have_url(re.compile(r"/reportable/$"))
    rows = page.get_by_role("table").get_by_role("row").filter(has_text=version.number)
    expect(rows).to_have_count(2)  # one for each registry
    fits(page, view, "queue")
    read_help(page, page, "Reportable cases", "Report a case")
    rows.filter(has_text=REGISTRY).get_by_role("link").click()
    expect(page.get_by_text("Text “keratosis”")).to_be_visible()
    expect(page.get_by_role("region", name="Other entries of this case")).to_contain_text(SEEDED)
    fits(page, view, "entry")

    page.get_by_role("link", name="Record report").click()
    form = page.get_by_role("dialog", name="Record report")
    field(form, "How it was reported").fill("Registry website, receipt 0000")
    fits(page, view, "record report")
    form.get_by_role("button", name="Record report").click()
    expect(page.get_by_text("Reported on", exact=True)).to_be_visible()
    fits(page, view, "reported entry")
    page.get_by_role("link", name="Return to queue").click()
    form = page.get_by_role("dialog", name="Return to queue")
    field(form, "Reason for returning it").fill("Recorded for the wrong case.")
    form.get_by_role("button", name="Return to queue").click()
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Recorded for the wrong case.")).to_be_visible()
    expect(history).to_contain_text("receipt 0000")

    page.get_by_role("link", name="Record as not reportable").click()
    form = page.get_by_role("dialog", name="Record as not reportable")
    field(form, "Why it is not reportable").fill("A benign keratosis.")
    form.get_by_role("button", name="Record as not reportable").click()
    expect(page.get_by_text("Recorded as not reportable.")).to_be_visible()
    page.goto(reverse("reportable:queue"))
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text(SEEDED)
    assert page.console_errors == []


def test_every_form_opens_as_a_dialog_and_cancel_returns(page: Page, demo):
    from accounts.models import User
    from reportable import services
    from reportable.models import QueuedReport, ReportableList, ReportableRule

    sign_a_report(demo)
    found, entry = ReportableList.objects.get(), QueuedReport.objects.get()
    rule = ReportableRule.objects.first()
    sign_in(page, "demo_supervisor", demo.password)
    lists = reverse("reportable:lists")
    of_list = reverse("reportable:list", args=[found.pk])
    of_entry = reverse("reportable:entry", args=[entry.pk])
    forms = (
        ("list-create", [], "New list", "Create list", lists),
        ("list-edit", [found.pk], "Edit list", "Save changes", of_list),
        ("rules-add", [found.pk], "Add rules", "Add rules", of_list),
        ("rule-retire", [rule.pk], "Retire rule", "Retire rule", of_list),
        ("reported", [entry.pk], "Record report", "Record report", of_entry),
        (
            "not-reportable",
            [entry.pk],
            "Record as not reportable",
            "Record as not reportable",
            of_entry,
        ),
        ("return", [entry.pk], "Return to queue", "Return to queue", of_entry),
    )
    assert {f"reportable:{name}" for name, *_ in forms} == REPORTABLE_DIALOGS
    for name, args, title, primary, destination in forms:
        if name == "return":
            services.record_not_reportable(
                actor=User.objects.get(username="demo_supervisor"),
                entry_id=entry.pk,
                reason="Benign",
            )
        path = reverse(f"reportable:{name}", args=args)
        check_direct_form_dialog(page, path, title=title, destination=destination, primary=primary)
    assert page.console_errors == []
