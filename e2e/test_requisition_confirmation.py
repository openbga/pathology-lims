"""Current case facts at confirmation and the staff view after the last hold ends."""

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_diagnosis import give, switch_to, two_part_case
from test_phone_layout import check

from accounts.models import User
from cases.tests.issued import correct_case
from cases.tests.test_corrections import details_of
from catalog.models import Stain
from catalog.services import create_reason
from clients.models import ClientContact, ClientSite
from histology.microtomy import prepare_from_part
from histology.services import correct_grossing
from histology.tests.test_staining_services import reject
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db(transaction=True)


def layout(page, view, label):
    if view.phone:
        problems = []
        check(page, label, problems)
        assert not problems, "\n".join(problems)
    else:
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert not page.console_errors


def test_review_current_case_before_confirmation_and_follow_the_preview_link(page, view, demo):
    case = two_part_case("E2E-REVIEW-RELABELLING")
    supervisor = User.objects.get(username="demo_supervisor")
    keeper = User.objects.get(username="demo_client_services")
    pathologist = User.objects.get(username="demo_pathologist")
    give(case, pathologist)
    reason = create_reason(actor=supervisor, code="CONFIRM", name="Check the container label")
    issue = raised(keeper, case, reason, case.parts.get(designator="A"), specimen_failure=True)
    contact = ClientContact.objects.create(
        client=case.client, name="Synthetic confirmation contact", phone="+000 555 0130"
    )
    site = ClientSite.objects.create(client=case.client, name="Synthetic reception office")
    sign_in(page, keeper.username, demo.password)
    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("link", name="Record client contact").click()
    summary = page.get_by_role("region", name=reason.name)
    expect(summary).to_contain_text(case.number)
    expect(summary).to_contain_text(f"{case.patient.number} (demonstration)")
    expect(summary).to_contain_text(case.client.name)
    expect(summary).to_contain_text("No site recorded")
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(page.get_by_text("If the case or a part changed", exact=False).first).to_be_visible()
    page.keyboard.press("Escape")
    pick(field(page, "Method"), label="Phone")
    pick(field(page, "Result"), label="Client confirmed relabelling")
    pick(field(page, "Client participant"), label=contact.name)
    expect(native_select(field(page, "When"))).to_have_value("now")
    correct_case(
        actor=supervisor,
        case_id=case.pk,
        reason="The office was missing.",
        **details_of(case, site=site.pk),
    )
    save = page.get_by_role("button", name="Record client contact", exact=True)
    save.click()
    expect(summary).to_contain_text(site.name)
    expect(page.get_by_text("Check the current case and choose", exact=False).first).to_be_visible()
    expect(native_select(field(page, "Result"))).to_have_value("")
    expect(native_select(field(page, "When"))).to_have_value("")
    expect(native_select(field(page, "Method"))).to_have_value("phone")
    expect(native_select(field(page, "Client participant"))).to_have_value(str(contact.pk))
    assert not issue.contacts.exists()
    layout(page, view, "Confirmation after a site correction")
    pick(field(page, "Result"), label="Client confirmed relabelling")
    pick(field(page, "When"), label="Now")
    save.click()
    expect(page.get_by_text("Client contact recorded.", exact=False).first).to_be_visible()
    decided(keeper, issue, "relabel", confirmation_id=issue.contacts.get().pk)
    switch_to(page, pathologist.username, demo.password)
    page.goto(reverse("signout:preview", args=[case.pk]))
    page.get_by_role("link", name="Requisition deficiencies on the case page").click()
    target = page.locator("#requisition-deficiencies:target")
    expect(target).to_be_in_viewport()
    expect(target).to_contain_text("No current requisition holds.")
    expect(target.get_by_role("link")).to_have_count(0)
    expect(target).not_to_contain_text(contact.name)
    layout(page, view, "Status after relabelling")


def test_review_unprintable_grossing_then_check_remaining_slide_work(page, view, demo):
    case = two_part_case("E2E-REVIEW-REJECTION")
    first, second = case.parts.order_by("sequence")
    supervisor = User.objects.get(username="demo_supervisor")
    keeper = User.objects.get(username="demo_client_services")
    cutter = User.objects.get(username="demo_histotechnologist")
    reason = create_reason(actor=supervisor, code="REVIEW", name="Container requires review")
    issue = raised(keeper, case, reason, first)
    grossing = first.grossing

    def correct(revision, description):
        return correct_grossing(
            actor=supervisor,
            case_id=case.pk,
            part_id=first.pk,
            expected_revision=revision,
            reason="Updated the description.",
            description=description,
            submission="none",
            tissue_kept=True,
            inking="",
            decalcification="",
        )

    revised = correct(grossing.revision, "Synthetic wording \u2603")
    sign_in(page, keeper.username, demo.password)
    page.goto(reverse("requisitions:decide", args=[case.pk, issue.pk]))
    pick(field(page, "Decision"), label="Rejected")
    field(page, "Decision note").fill("Synthetic material rejected.")
    field(page, "Condition for the report").fill("Container was leaking.")
    field(page, "Disposition for the report").fill("Returned to sender.")
    reviewed = field(page, "I reviewed the grossing, blocks and slides listed above")
    save = page.get_by_role("button", name="Record decision", exact=True)
    reviewed.check()
    save.click()
    expect(
        page.get_by_text("Have it corrected in Grossing and blocks", exact=False).first
    ).to_be_visible()
    layout(page, view, "Correct the description before rejecting a part")
    correct(revised.revision, grossing.description)
    save.click()
    expect(page.get_by_text("This page is out of date", exact=False).first).to_be_visible()
    expect(reviewed).not_to_be_checked()
    expect(field(page, "Decision note")).to_have_value("Synthetic material rejected.")
    reviewed.check()
    save.click()
    expect(page.get_by_text("Decision recorded.", exact=False).first).to_be_visible()
    (slide,) = prepare_from_part(
        actor=cutter,
        case_id=case.pk,
        part_id=second.pk,
        first=1,
        count=1,
        kind="touch",
        stain=Stain.objects.get(code="HE").pk,
    )
    reject(cutter, case, slide)
    switch_to(page, cutter.username, demo.password)
    page.goto(reverse("histology:slides", args=[case.pk]))
    expect(page.get_by_text("No blocks awaiting first slides", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Cut again slide B-1")).to_be_visible()
    layout(page, view, "Remaining recut")
