"""Follow identifier-only queues in the demonstration laboratory."""

import pytest
from django.urls import reverse
from django.utils import timezone
from helpers import field, sign_in
from playwright.sync_api import expect
from test_dashboard import figure_count, list_total
from test_diagnosis import switch_to
from test_documentation import help_id, open_help
from test_report_addenda import check_layout
from test_sign_out import header

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def queue_examples(demo):
    """Place synthetic orders through the ordinary services on fresh demo cases."""
    from accounts.models import User
    from cases.days import laboratory_date
    from cases.seed import demo_cases
    from catalog.models import Priority
    from further_work import selectors, services
    from further_work.models import Kind, order_number
    from histology.microtomy import Cut, cut_slides
    from histology.models import Block, SlideKind
    from histology.services import gross_part
    from histology.tests.helpers import accession_case
    from reports.models import ReportVersion
    from reports.tests.conftest import sign
    from signout.diagnosis import save_diagnosis
    from signout.services import assign_case

    source = demo_cases(["DEMO-REQ-002"])["DEMO-REQ-002"]
    source_part = source.parts.get()
    staff = {
        role: User.objects.get(username=f"demo_{role}")
        for role in (
            "client_services",
            "histotechnologist",
            "pathologist",
            "pathologists_assistant",
            "supervisor",
        )
    }
    actor = staff["pathologist"]
    examples = {}
    for signed in (False, True):
        case = accession_case(
            actor=staff["client_services"],
            client=source.client_id,
            case_type=source.case_type_id,
            patient=source.patient_id,
            priority=Priority.objects.get(code="ASAP").pk if signed else source.priority_id,
            site=source.site_id,
            ordering_clinician=source.ordering_clinician_id,
            received_via=source.received_via,
            collected_on=laboratory_date(timezone.now()),
            parts=[
                {
                    "site_text": "Demonstration specimen",
                    "procedure": source_part.procedure_id,
                    "fixative": source_part.fixative_id,
                }
            ],
            demonstration=True,
        )
        part = case.parts.get()
        gross_part(
            actor=staff["pathologists_assistant"],
            case_id=case.pk,
            part_id=part.pk,
            description="Synthetic requisition material recorded.",
            submission="entire",
            tissue_kept=False,
            blocks=["Demonstration block"],
        )
        block = Block.objects.get(part=part)
        cut_slides(
            actor=staff["histotechnologist"],
            case_id=case.pk,
            cuts=[Cut(block.pk, 1, 1)],
            kind=SlideKind.UNSTAINED,
        )
        assign_case(actor=staff["supervisor"], case_id=case.pk, pathologist=actor.pk, seen=None)
        target_id = None
        if signed:
            save_diagnosis(
                actor=actor, case_id=case.pk, parts=[part.pk], text="Demonstration diagnosis."
            )
            sign(actor, case, password=demo.password)
            target_id = ReportVersion.objects.get(report__case=case).pk
        fields = dict(
            actor=actor,
            case_id=case.pk,
            kind=Kind.UNSTAINED,
            source=f"block:{block.pk}",
            reason="Synthetic further-work example for the queues.",
            target_id=target_id,
        )
        placed = services.place(**fields, token=selectors.options(actor, case.pk).token)
        if not signed:
            services.place(**fields, token=selectors.options(actor, case.pk).token)
        examples[signed] = (
            case.number,
            order_number(case.number, placed.sequence),
            case.patient.number,
        )
    return examples


def _check_columns(page, view, table, identifier):
    def columns():
        if view.phone:
            page.get_by_role("button", name="Filter and sort").click()
        page.get_by_role("button", name="Columns", exact=True).click()
        return page.get_by_role("dialog", name="Columns", exact=True)

    def locked(dialog):
        key = dialog.get_by_role("checkbox", name=identifier, exact=True)
        expect(key).to_be_checked()
        expect(key).to_be_disabled()

    dialog = columns()
    locked(dialog)
    mode = dialog.get_by_role("checkbox", name="When requested", exact=True)
    expect(mode).to_be_checked()
    with page.expect_response(
        lambda reply: reply.url.endswith(reverse("preference")) and reply.request.method == "POST"
    ) as saved:
        mode.uncheck()
    assert saved.value.ok
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.reload()
    dialog = columns()
    expect(mode).not_to_be_checked()
    locked(dialog)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(table.locator('thead [data-vr-col="mode"]')).to_have_count(0)


def test_waiting_to_bench_and_shared_addendum(page, demo, queue_examples, view):
    unsigned, signed = queue_examples[False], queue_examples[True]
    dashboard_url = reverse("dashboard")
    sign_in(page, "demo_pathologist", demo.password)
    my_figure = page.locator('[data-figure="my_waiting_for_further_work"]')
    count = figure_count(my_figure)
    assert count >= 2
    my_figure.press("Enter")
    work = page.get_by_role("table", name="Further work", exact=True)
    assert list_total(page) == count
    for case_number, _, patient_number in (signed, unsigned):
        link = work.get_by_role("link", name=case_number, exact=True)
        expect(link).to_be_visible()
        expect(page.get_by_role("main")).not_to_contain_text(patient_number)
    check_layout(
        page, view, "Further work", links=(work.get_by_role("link", name=unsigned[0], exact=True),)
    )
    expect(page.get_by_role("link", name="Further work", exact=True)).to_have_attribute(
        "aria-current", "page"
    )
    my_list_url = page.url
    _check_columns(page, view, work, "Case number")
    opencase = work.get_by_role("link", name=unsigned[0], exact=True)
    oldest = work.get_by_role("link", name=unsigned[1], exact=True)
    newer_number = f"{unsigned[0]}-FWORK-2"
    check_layout(page, view, "Further work links", links=(opencase, oldest))
    expect(work.get_by_role("link", name=newer_number, exact=True)).to_have_count(0)
    open_help(page)
    assert help_id(page) == "further-work-waiting"
    expect(page.locator("#vr-documentation")).to_contain_text("Oldest open order")
    page.get_by_role("button", name="Close documentation").press("Enter")
    opencase.press("Enter")
    expect(page.get_by_role("heading", level=1, name=unsigned[0], exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=newer_number, exact=True)).to_be_visible()
    page.goto(my_list_url)
    oldest.press("Enter")
    expect(page.get_by_role("heading", level=1, name=unsigned[1], exact=True)).to_be_visible()

    switch_to(page, "demo_histotechnologist", demo.password)
    expect(page).to_have_url(dashboard_url)
    figure = page.get_by_role("table", name="Further work to cut and stain")
    levels = page.get_by_role("link", name="Levels and recuts", exact=True)
    level_row = figure.get_by_role("row").filter(has=levels)
    level_total = int(level_row.locator("td").first.inner_text())
    assert level_total >= 2
    levels.press("Enter")
    expect(page).to_have_url(reverse("further_work:queue", query={"kind": "levels"}))
    assert list_total(page) == level_total
    queue = page.get_by_role("table", name="Further work to cut and stain", exact=True)
    _check_columns(page, view, queue, "Order")
    link = queue.get_by_role("link", name=signed[1], exact=True)
    check_layout(page, view, "Further work to cut and stain", links=(link,))
    expect(queue).not_to_contain_text(signed[2])
    link.press("Enter")
    expect(page.get_by_role("heading", level=1, name=signed[1])).to_be_visible()
    header(page).get_by_role("link", name="Record output").press("Enter")
    dialog = page.get_by_role("dialog", name="Record output")
    submit = dialog.get_by_role("button", name="Record output", exact=True)
    expect(submit).to_be_enabled()
    if view.phone:
        assert submit.bounding_box()["height"] >= 44
    submit.press("Enter")
    expect(page.get_by_text("Awaiting addendum", exact=True)).to_be_visible()

    switch_to(page, "demo_pathologist", demo.password)
    page.goto(my_list_url)
    waiting = page.get_by_role("table", name="Further work", exact=True)
    expect(waiting.get_by_role("link", name=signed[0], exact=True)).to_have_count(0)
    expect(waiting.get_by_role("link", name=unsigned[0], exact=True)).to_be_visible()
    page.get_by_role("link", name="Awaiting addendum", exact=True).press("Enter")
    awaiting = page.get_by_role("table", name="Awaiting addendum", exact=True)
    _check_columns(page, view, awaiting, "Order")
    completed = awaiting.get_by_role("link", name=signed[1], exact=True)
    check_layout(page, view, "Awaiting addendum", links=(completed,))
    completed.press("Enter")
    header(page).get_by_role("link", name="Add addendum").press("Enter")
    expect(page.get_by_role("heading", level=1, name="Add addendum")).to_be_visible()
    expect(field(page, "Further-work results")).to_be_visible()
    expect(page.get_by_role("main")).not_to_contain_text(signed[2])
    field(page, "Addendum text").fill("Demonstration follow-up documented.")
    field(page, "Further-work results").fill("Demonstration findings recorded.")
    header(page).get_by_role("button", name="Review addendum").press("Enter")
    field(page, "Your password").fill(demo.password)
    header(page).get_by_role("button", name="Sign addendum", exact=True).press("Enter")
    expect(page.get_by_role("heading", level=1, name=f"{signed[0]}-R2")).to_be_visible()
    page.goto(reverse("further_work:awaiting"))
    expect(page.get_by_role("link", name=signed[1], exact=True)).to_have_count(0)
