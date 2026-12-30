"""Archive filing on the demonstration's synthetic laboratory: a histotechnologist scans the blocks
and slides of a signed-out case into a demonstration box, moves the box with a reason, and a
pathologist finds where they are filed. A histotechnologist answers the demonstration's retrieval
request: records the loan, scans an item out and back in. A supervisor authorizes the disposal of a
signed-out case's blocks past their retain-until date and a histotechnologist records it. A lent
block waits for its return before a send-out or an order for further work. Plus the phone sweep of
the archive pages, in both themes."""

import datetime
import re

import pytest
from conftest import View
from django.urls import reverse
from helpers import check_direct_form_dialog, field, pick, sign_in
from playwright.sync_api import Page, expect
from test_documentation import help_id, open_help
from test_phone_layout import check
from test_processing import assert_phone

from accounts.models import User
from archive import loans
from archive.disposals import authorize_disposal
from archive.models import Box, Disposal, Loan, LoanItem
from archive.services import file_item
from cases.seed import demo_cases
from custody import material
from further_work.models import Kind as Work
from further_work.models import Order
from histology.models import Slide
from reports.models import ReportVersion
from reports.seed import EXAMPLE
from reports.tests.conftest import sign
from stations.models import Kind

pytestmark = pytest.mark.django_db(transaction=True)

ARCHIVE_DIALOGS = {
    "archive:box-create",
    "archive:box-move",
    "archive:remove",
    "archive:loan-create",
    "archive:loan-authorize",
    "archive:loan-cancel",
    "archive:disposal-authorize",
    "archive:disposal-record",
    "archive:disposal-cancel",
}


def signed_demo(password):
    """Sign out the demonstration's example case in this test only, and return it with the
    identifiers of its blocks and slides."""
    author = User.objects.get(username="demo_pathologist")
    case = demo_cases([EXAMPLE])[EXAMPLE]
    sign(author, case, password=password)
    key = material.case_key(author, case.pk)
    labels = [
        record.item.identifier
        for record in material.items(key)
        if record.item.kind in (Kind.BLOCK, Kind.SLIDE) and not record.status
    ]
    return case, labels


def pass_retention():
    """Put the example case's blocks past their retain-until date, before it is signed out: its
    collection day corrected ten days back (the demonstration's cases are collected the day they
    are seeded), its demonstration hold released and the blocks' rules replaced by one day from
    collection. The blocks are due for disposal once the case is signed out."""
    from cases.models import Case
    from cases.tests import issued
    from cases.tests.test_corrections_concurrency import details_of
    from retention.models import RetentionHold, RetentionRule
    from retention.services import create_rule, release_hold

    supervisor = User.objects.get(username="demo_supervisor")
    record = Case.objects.get(pk=demo_cases([EXAMPLE])[EXAMPLE].pk)
    issued.correct_case(
        actor=supervisor,
        case_id=record.pk,
        expected_revision=record.revision,
        expected_patient=record.patient_id,
        reason="Demonstration: the requisition gives an earlier collection day.",
        **details_of(record, collected_on=record.collected_on - datetime.timedelta(days=10)),
    )
    for hold in RetentionHold.objects.filter(case=record, released_at=None):
        release_hold(
            actor=supervisor, case_id=record.pk, hold_id=hold.pk, reason="Demonstration: closed"
        )
    RetentionRule.objects.filter(item_type="block").update(is_active=False)
    create_rule(
        actor=supervisor,
        item_type="block",
        amount=1,
        unit="days",
        starts_from="collection",
        source="Demonstration value, invented for the synthetic laboratory",
    )


def due_demo(password):
    """The example case signed out with its blocks past their retain-until date."""
    pass_retention()
    return signed_demo(password)


def scan(page: Page, identifier: str):
    field(page, "Identifier").fill(identifier)
    field(page, "Identifier").press("Enter")


def test_histotechnologist_files_a_signed_case_and_moves_the_box(page: Page, demo, view: View):
    case, labels = signed_demo(demo.password)
    assert labels
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(reverse("archive:boxes"))
    expect(page.get_by_role("heading", level=1, name="Archive")).to_be_visible()
    page.get_by_role("link", name="DEMO-BLK-001").click()
    expect(page.get_by_role("heading", level=1, name="Box DEMO-BLK-001")).to_be_visible()

    scan(page, case.number)
    expect(page.get_by_text("Scan the identifier of a block or a slide.")).to_be_visible()
    expect(field(page, "Identifier")).to_be_focused()
    for label in labels:
        scan(page, label)
        expect(page.get_by_text(f"{label} filed.")).to_be_visible()
        expect(field(page, "Identifier")).to_be_focused()
    contents = page.get_by_role("region", name="Contents")
    for label in labels:
        expect(contents.get_by_role("link", name=label, exact=True)).to_be_visible()

    page.get_by_role("link", name="Move box").click()
    field(page, "Drawer").fill("Drawer 4")
    field(page, "Reason for move").fill("Drawer 1 is full")
    page.get_by_role("button", name="Move box").click()
    expect(page.get_by_text("Box moved. Everything filed in it moved with it.")).to_be_visible()
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Drawer 1 is full")).to_be_visible()

    page.goto(reverse("cases:detail", args=[case.pk]))
    archive = page.get_by_role("region", name="Archive")
    expect(archive.get_by_role("row").filter(has_text=labels[-1])).to_contain_text("Drawer 4")


def test_a_pathologist_finds_where_a_case_is_filed_but_cannot_file(page: Page, demo):
    case, labels = signed_demo(demo.password)
    histotechnologist = User.objects.get(username="demo_histotechnologist")
    box = Box.objects.get(code="DEMO-SLD-001")
    file_item(actor=histotechnologist, box_id=box.pk, identifier=labels[-1])
    sign_in(page, "demo_pathologist", demo.password)
    page.goto(reverse("archive:find"))
    scan(page, case.number)
    found = page.get_by_role("region", name="Where it is filed")
    expect(found.get_by_role("row").filter(has_text=labels[-1])).to_contain_text("DEMO-SLD-001")
    expect(found.get_by_text("Not filed").first).to_be_visible()
    page.goto(reverse("archive:box", args=[box.pk]))
    expect(page.get_by_role("link", name="Move box")).to_have_count(0)
    expect(page.get_by_role("button", name="File item")).to_have_count(0)
    open_help(page)
    assert help_id(page) == "archive-box"


def test_histotechnologist_lends_a_signed_case_from_the_demonstration_request(
    page: Page, demo, view: View
):
    case, labels = signed_demo(demo.password)
    loan = Loan.objects.get(case=case)
    sign_in(page, "demo_histotechnologist", demo.password)
    work = page.get_by_role("region", name="Work", exact=True)
    work.locator("[data-figure=retrieval_requests]").click()
    expect(page.get_by_role("heading", level=1, name="Loans and retrievals")).to_be_visible()
    page.get_by_role("link", name=f"Loan {loan.pk}", exact=True).click()
    expect(page.get_by_role("heading", level=1, name=f"Loan {loan.pk}")).to_be_visible()
    expect(page.get_by_text("Example Oncology Group (demonstration)")).to_be_visible()

    page.get_by_role("link", name="Record loan").click()
    field(page, "Borrower").fill("Example Teaching Hospital (demonstration)")
    due = datetime.date.today() + datetime.timedelta(days=21)
    field(page, "Return by").fill(due.isoformat())
    field(page, "Written authorization").fill("Signed request form, demonstration loan binder")
    page.get_by_role("button", name="Record loan").click()
    expect(page.get_by_text("Loan recorded. Scan each block or slide out on it.")).to_be_visible()

    scan(page, labels[0])
    expect(page.get_by_text(f"{labels[0]} sent out on loan {loan.pk}.")).to_be_visible()
    expect(field(page, "Identifier")).to_be_focused()
    items = page.get_by_role("region", name="Items")
    expect(items.get_by_role("row").filter(has_text=labels[0])).to_contain_text("Out")

    page.get_by_role("link", name="Record return").click()
    field(page, "Identifier").fill(labels[0])
    page.get_by_label("Damaged").check()
    page.get_by_role("button", name="Record return").click()
    expect(page.get_by_text(loans.NOTE_NEEDED)).to_be_visible()
    field(page, "Note").fill("Cracked coverslip")
    page.get_by_role("button", name="Record return").click()
    expect(page.get_by_text(f"{labels[0]} returned.")).to_be_visible()
    expect(page.get_by_role("heading", level=1, name=f"Loan {loan.pk}")).to_be_visible()
    expect(items.get_by_role("row").filter(has_text=labels[0])).to_contain_text(
        "Damaged: Cracked coverslip"
    )
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Returned", exact=True)).to_be_visible()

    page.goto(reverse("cases:detail", args=[case.pk]))
    archive = page.get_by_role("region", name="Archive")
    expect(archive.get_by_role("link", name=f"Loan {loan.pk}")).to_be_visible()
    open_help(page)
    assert help_id(page) == "cases-detail"


def test_a_lent_block_waits_for_its_return_before_a_send_out_or_an_order(
    page: Page, demo, view: View
):
    """The bench lends a signed case's blocks and slides. The send-out form says they are on loan
    and the order form offers nothing, until the block is back and a recut is ordered from it."""
    case, labels = signed_demo(demo.password)
    block = next(label for label in labels if label.count("-") == 2)
    loan = Loan.objects.get(case=case)
    histotechnologist = User.objects.get(username="demo_histotechnologist")
    loans.authorize_loan(
        actor=histotechnologist,
        loan_id=loan.pk,
        expected_revision=loan.revision,
        borrower="Example Teaching Hospital (demonstration)",
        authorization="Signed request form, demonstration loan binder",
        due_on=datetime.date.today() + datetime.timedelta(days=21),
    )
    on_loan = reverse("archive:loan", args=[loan.pk])
    send_out = reverse("referrals:dispatch-create", args=[case.pk])
    ordering = reverse("further_work:order", args=[case.pk])
    dialog = page.locator("#vr-form-dialog")

    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(on_loan)
    scan(page, block)
    expect(page.get_by_text(f"{block} sent out on loan {loan.pk}.")).to_be_visible()
    lent = LoanItem.objects.get(loan=loan)
    page.goto(send_out)
    unavailable = dialog.get_by_role("region", name="Unavailable blocks and slides")
    row = unavailable.get_by_text(re.compile(rf"^{re.escape(block)}\b")).first
    expect(row).to_be_visible()
    expect(unavailable).to_contain_text("On loan")
    expect(dialog).not_to_contain_text("Example Teaching Hospital")
    expect(
        dialog.get_by_role("checkbox", name=re.compile(rf"^{re.escape(block)} · "))
    ).to_have_count(0)
    assert_phone(page, view, send_out)

    page.context.clear_cookies()
    sign_in(page, "demo_pathologist", demo.password)
    page.goto(ordering)
    expect(dialog.get_by_text("No available source", exact=True)).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(on_loan)
    page.get_by_role("link", name="Record return").click()
    field(page, "Identifier").fill(block)
    page.get_by_label("As sent").check()
    page.get_by_role("button", name="Record return").click()
    expect(page.get_by_text(f"{block} returned.")).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_pathologist", demo.password)
    page.goto(ordering)
    target = ReportVersion.objects.get(report__case=case)
    pick(field(dialog, "Report version"), str(target.pk))
    pick(field(dialog, "Source"), f"block:{lent.block_id}")
    pick(field(dialog, "Kind of work"), Work.RECUT)
    routine = Slide.objects.filter(block=lent.block_id).first().stain_revision
    pick(field(dialog, "Stain revision"), str(routine.pk))
    field(dialog, "Reason").fill("Example recut after the loan.")
    assert_phone(page, view, ordering)
    dialog.get_by_role("button", name="Order further work", exact=True).click()
    expect(dialog).to_be_hidden()
    order = Order.objects.get(case=case)
    expect(
        page.get_by_role("heading", level=1, name=f"{case.number}-FWORK-{order.sequence}")
    ).to_be_visible()
    assert order.block_id == lent.block_id and order.kind == Work.RECUT


def test_supervisor_authorizes_and_histotechnologist_records_a_disposal(
    page: Page, demo, view: View
):
    case, labels = due_demo(demo.password)
    blocks = [label for label in labels if label.count("-") == 2]
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("archive:boxes"))
    page.get_by_role("link", name="Disposals", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="Disposals")).to_be_visible()
    page.get_by_role("link", name="Due for disposal").first.click()
    expect(page.get_by_role("heading", level=1, name="Due for disposal")).to_be_visible()
    expect(page.get_by_role("link", name=case.number)).to_be_visible()
    open_help(page)
    assert help_id(page) == "archive-disposal-due"
    # The open panel follows navigation and would cover the form's buttons.
    page.locator("#vr-documentation").get_by_role("button", name="Close documentation").click()
    expect(page.locator("#vr-documentation")).to_be_hidden()
    page.goto(reverse("archive:disposal-authorize"))
    expect(page.get_by_role("heading", level=1, name="Authorize disposal")).to_be_visible()
    expect(page.get_by_label(re.compile(f"^{case.number}: "))).to_be_checked()
    field(page, "Method").fill("Incineration by the clinical waste contractor (demonstration)")
    page.get_by_role("button", name="Authorize disposal").click()
    expect(page.get_by_role("heading", level=1, name=re.compile(r"^Disposal \d+$"))).to_be_visible()
    disposal = Disposal.objects.get()
    expect(page.get_by_role("heading", level=1, name=f"Disposal {disposal.pk}")).to_be_visible()
    expect(page.get_by_text(f"Disposal {disposal.pk} authorized for")).to_be_visible()
    items = page.get_by_role("region", name="Items")
    for label in blocks:
        expect(items.get_by_text(label, exact=True)).to_be_visible()

    page.context.clear_cookies()
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(reverse("archive:disposal", args=[disposal.pk]))
    page.get_by_role("link", name="Record disposal").click()
    expect(field(page, "Disposed of on")).to_have_value(datetime.date.today().isoformat())
    page.get_by_role("button", name="Record disposal").click()
    expect(page.get_by_text("Disposal recorded.")).to_be_visible()
    expect(page.get_by_text("Disposed of", exact=True).first).to_be_visible()
    history = page.get_by_role("region", name="History")
    expect(history.get_by_text("Disposal recorded", exact=True)).to_be_visible()

    page.goto(reverse("cases:detail", args=[case.pk]))
    archive = page.get_by_role("region", name="Archive")
    row = archive.get_by_role("row", name=re.compile(rf"^{re.escape(blocks[0])} "))
    expect(row).to_contain_text("Disposed of")


def test_every_archive_form_opens_as_a_dialog_and_cancel_leaves_it(page: Page, demo):
    case, labels = due_demo(demo.password)
    supervisor = User.objects.get(username="demo_supervisor")
    box = Box.objects.get(code="DEMO-SLD-001")
    filing = file_item(actor=supervisor, box_id=box.pk, identifier=labels[-1]).filing
    loan = Loan.objects.get(case=case)
    sign_in(page, "demo_supervisor", demo.password)
    on_box = reverse("archive:box", args=[box.pk])
    on_loan = reverse("archive:loan", args=[loan.pk])

    def check_forms(*forms):
        for name, args, title, primary, destination in forms:
            check_direct_form_dialog(
                page,
                reverse(f"archive:{name}", args=args),
                title=title,
                destination=destination,
                primary=primary,
            )
        return {f"archive:{name}" for name, *_ in forms}

    checked = check_forms(
        ("box-create", [], "New box", "Create box", reverse("archive:boxes")),
        ("box-move", [box.pk], "Move box", "Move box", on_box),
        ("remove", [box.pk, filing.pk], "Remove from box", "Remove from box", on_box),
        ("loan-create", [], "New request", "Record request", reverse("archive:loans")),
        ("loan-authorize", [loan.pk], "Record loan", "Record loan", on_loan),
        ("loan-cancel", [loan.pk], "Cancel request", "Cancel request", on_loan),
        (
            "disposal-authorize",
            [],
            "Authorize disposal",
            "Authorize disposal",
            reverse("archive:disposals"),
        ),
    )
    # Authorizing takes every item that is due, so the form above comes first.
    disposal = authorize_disposal(
        actor=supervisor, case_ids=[case.pk], method="Incineration (demonstration)"
    )
    on_disposal = reverse("archive:disposal", args=[disposal.pk])
    checked |= check_forms(
        ("disposal-record", [disposal.pk], "Record disposal", "Record disposal", on_disposal),
        ("disposal-cancel", [disposal.pk], "Cancel disposal", "Cancel disposal", on_disposal),
    )
    assert checked == ARCHIVE_DIALOGS
    assert page.console_errors == []


PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_archive_pages_fit_a_phone(page: Page, demo, phone, scheme):
    case, labels = due_demo(demo.password)
    disposal = authorize_disposal(
        actor=User.objects.get(username="demo_supervisor"),
        case_ids=[case.pk],
        method="Incineration by the clinical waste contractor (demonstration)",
    )
    histotechnologist = User.objects.get(username="demo_histotechnologist")
    box = Box.objects.get(code="DEMO-BLK-001")
    filing = file_item(actor=histotechnologist, box_id=box.pk, identifier=labels[0]).filing
    loan = Loan.objects.get(case=case)
    loans.authorize_loan(
        actor=histotechnologist,
        loan_id=loan.pk,
        expected_revision=loan.revision,
        borrower="Example Teaching Hospital (demonstration)",
        authorization="Signed request form, demonstration loan binder",
        due_on=datetime.date.today() + datetime.timedelta(days=21),
    )
    loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=labels[0])
    waiting = loans.request_loan(
        actor=histotechnologist,
        case_number=case.number,
        requester="Example Oncology Group (demonstration)",
        purpose="Demonstration request: a second opinion.",
        needed_by=datetime.date.today() + datetime.timedelta(days=7),
    )
    page.set_viewport_size(phone)
    page.emulate_media(color_scheme=scheme)
    problems = []
    sign_in(page, "demo_histotechnologist", demo.password)
    for url in (
        reverse("archive:boxes"),
        reverse("archive:box-create"),
        reverse("archive:box", args=[box.pk]),
        reverse("archive:box-move", args=[box.pk]),
        reverse("archive:remove", args=[box.pk, filing.pk]),
        reverse("archive:find"),
        reverse("archive:loans"),
        reverse("archive:loan-create"),
        reverse("archive:loan-authorize", args=[waiting.pk]),
        reverse("archive:loan", args=[loan.pk]),
        reverse("archive:loan-cancel", args=[loan.pk]),
        reverse("archive:loan-return", args=[loan.pk]),
        reverse("archive:disposals"),
        reverse("archive:disposal-due"),
        reverse("archive:disposal", args=[disposal.pk]),
        reverse("archive:disposal-record", args=[disposal.pk]),
        reverse("cases:detail", args=[case.pk]),
    ):
        page.goto(url)
        check(page, url, problems)
    assert not problems, "\n".join(problems)
