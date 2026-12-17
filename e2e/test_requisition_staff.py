"""Receipt, follow-up and authorization in the staff interface with synthetic cases."""

import re
from datetime import timedelta

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in, sign_out
from playwright.sync_api import expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)

NOTE = "Synthetic inquiry about a leaking container."
REASON = "Container leak observed at receipt"


def _assert_layout(page, label, phone, problems):
    if phone:
        check(page, label, problems)
    else:
        assert page.evaluate("document.documentElement.scrollWidth") <= page.viewport_size["width"]


def test_record_and_resolve_requisition_follow_up(page, demo, view):
    from django.utils import timezone

    from cases.days import laboratory_zone
    from cases.models import Case
    from clients.models import ClientContact
    from requisitions.models import Decision

    if view.phone:
        page.set_viewport_size({"width": 360, "height": 844})
    example = (
        Case.objects.filter(is_demonstration=True)
        .select_related("patient", "client", "case_type")
        .first()
    )
    assert example
    clinic_contact = ClientContact.objects.create(
        client=example.client, name="Fictional Intake Representative", phone="+000 555 0130"
    )
    ClientContact.objects.bulk_create(
        ClientContact(
            client=example.client, name=f"Synthetic office contact {i}", phone="+000 555 0131"
        )
        for i in range(1, 15)
    )
    problems = []
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("catalog:deficiency-reason-list"))
    page.get_by_role("link", name="New deficiency reason").first.click()
    field(page, "Name").fill(REASON)
    field(page, "Code").fill("E2E-LEAK")
    page.get_by_role("button", name="Create deficiency reason").click()
    expect(page.get_by_role("heading", level=1, name=REASON)).to_be_visible()
    sign_out(page, who=r"^(Demo |E2E |Account)")
    sign_in(page, "demo_client_services", demo.password)

    page.goto(reverse("cases:new"))
    pick(field(page, "Client organization"), label=example.client.name)
    page.get_by_role("button", name="Continue", exact=True).click()
    field(page, "Patient number or identifier").fill(example.patient.number)
    page.get_by_role("button", name="Find patient", exact=True).click()
    expect(page.get_by_role("radio", name=re.compile(example.patient.number))).to_be_checked()
    pick(field(page, "Case type"), label=example.case_type.name)
    field(page, "Collection date").fill(example.collected_on.isoformat())
    pick(field(page, "Arrived by"), label="Courier")
    field(page, "Submitter's reference").fill("E2E-DEFICIENCY-RECEIPT")
    part = page.get_by_role("group", name="Part A", exact=True)
    field(part, "Site").fill("Left forearm")
    pick(field(part, "Procedure"), label="Punch biopsy")
    pick(field(part, "Fixative"), label="10% neutral buffered formalin")
    pick(field(page, "Deficiency reason"), label=REASON)
    pick(field(page, "Affected material"), label="Part A")
    pick(field(page, "Type of deficiency"), label="Hold for failed specimen criteria")
    field(page, "Internal note").fill(NOTE)
    requested = timezone.localtime(timezone.now(), laboratory_zone()) - timedelta(days=1)
    field(page, "Oral request time").fill(requested.strftime("%Y-%m-%d %H:%M:%S"))
    page.get_by_role("button", name="Add part", exact=True).click()
    expect(field(page, "Internal note")).to_have_value(NOTE)
    _assert_layout(page, "Accession with follow-up", view.phone, problems)
    page.get_by_role("button", name="Accession case", exact=True).click()

    record = Case.objects.get(submitter_reference="E2E-DEFICIENCY-RECEIPT")
    expect(page.get_by_role("heading", level=1, name=record.number)).to_be_visible()
    issues = page.get_by_role("region", name="Requisition deficiencies")
    oral_request = page.get_by_role("region", name="Oral request")
    expect(issues.get_by_text(NOTE, exact=True)).to_be_visible()
    expect(oral_request.get_by_text("Pending", exact=True)).to_be_visible()
    _assert_layout(page, "Case with hold and oral request", view.phone, problems)

    issues.get_by_role("link", name="Record client contact").click()
    pick(field(page, "Method"), label="Phone")
    pick(field(page, "Result"), label="Client confirmed relabelling")
    # The case-scoped contact options are filtered in the widget, with keyboard selection.
    picker = field(page, "Client participant")
    native = native_select(picker)
    picker.click()
    search = native.locator("xpath=following-sibling::div[1]").locator("input.dropdown-input")
    search.fill(clinic_contact.name)
    expect(page.get_by_role("option", name=clinic_contact.name)).to_be_visible()
    search.press("ArrowDown")
    search.press("Enter")
    expect(native).to_have_value(str(clinic_contact.pk))
    _assert_layout(page, "Record client contact", view.phone, problems)
    page.get_by_role("button", name="Record client contact", exact=True).click()
    expect(issues.get_by_text("Client confirmed relabelling", exact=True)).to_be_visible()

    issues.get_by_role("link", name="Record decision").click()
    page.locator(".vr-topbar [data-vr-documentation-toggle]").click()
    expect(page.get_by_text("Review the current affected parts", exact=False).first).to_be_visible()
    page.keyboard.press("Escape")
    pick(field(page, "Decision"), label="Relabelled")
    confirmed_at = timezone.localtime(
        record.deficiencies.get().contacts.get().occurred_at, laboratory_zone()
    )
    pick(
        field(page, "Client confirmation"),
        label=f"{clinic_contact.name} · {confirmed_at:%Y-%m-%d %H:%M:%S %Z}",
    )
    field(page, "Decision note").fill("Recorded the client's confirmation.")
    field(page, "Condition for the report").fill("Container leaked on arrival.")
    field(page, "Disposition for the report").fill("Specimen accepted after laboratory review.")
    _assert_layout(page, "Record decision", view.phone, problems)
    page.get_by_role("button", name="Record decision", exact=True).click()
    expect(issues.get_by_text("Relabelled", exact=True)).to_be_visible()
    assert (
        Decision.objects.get(deficiency__case=record).confirmation.client_name
        == clinic_contact.name
    )

    oral_request.get_by_role("link", name="Record solicitation").click()
    pick(field(page, "Method"), label="Phone")
    pick(field(page, "Result"), label="Could not reach the client")
    page.get_by_role("button", name="Record solicitation", exact=True).click()
    expect(oral_request.get_by_text("Could not reach the client", exact=True)).to_be_visible()
    expect(oral_request.get_by_text("Pending", exact=True)).to_be_visible()
    oral_request.get_by_role("link", name="Attach written authorization").click()
    page.locator('input[type="file"]').set_input_files(
        {
            "name": "Fictional patient filename.txt",
            "mimeType": "text/plain",
            "buffer": b"Synthetic file",
        }
    )
    _assert_layout(page, "Attach written authorization", view.phone, problems)
    page.get_by_role("button", name="Attach written authorization", exact=True).click()
    expect(oral_request.get_by_text("Attached", exact=True)).to_be_visible()
    expect(oral_request.get_by_role("link", name="Download authorization 1")).to_be_visible()
    expect(oral_request.get_by_text("Fictional patient filename", exact=False)).to_have_count(0)
    expect(oral_request.get_by_role("link", name="Withdraw authorization 1")).to_have_count(0)

    sign_out(page, who=r"^(Demo |E2E |Account)")
    sign_in(page, "demo_supervisor", demo.password)
    page.goto(reverse("cases:detail", args=[record.pk], fragment="oral-request"))
    oral_request.get_by_role("link", name="Withdraw authorization 1").click()
    expect(page.get_by_text("This is the last active authorization.", exact=False)).to_be_visible()
    field(page, "Reason for withdrawal").fill("Replaced the synthetic authorization.")
    field(page, "I checked the patient and the authorization to withdraw").check()
    _assert_layout(page, "Withdraw authorization", view.phone, problems)
    page.get_by_role("button", name="Withdraw authorization", exact=True).click()
    expect(oral_request.get_by_text("Pending", exact=True)).to_be_visible()
    expect(oral_request.get_by_text("Withdrawn", exact=True)).to_be_visible()
    _assert_layout(page, "Case with withdrawn authorization", view.phone, problems)
    assert not problems, "\n".join(problems)
    assert not page.console_errors
    expect(issues.get_by_text(clinic_contact.name, exact=False)).to_have_count(2)
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
    expect(issues).not_to_contain_text(clinic_contact.name)
    expect(issues.get_by_text("Reopen the case to read contact history.")).to_be_visible()
    expect(issues.get_by_text("Reopen the case to read the confirmation.")).to_be_visible()


def test_reject_last_material_only_after_review_and_explicit_cancellation(page, demo, view):
    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from cases.days import laboratory_date
    from cases.models import Case
    from cases.services import accession_case
    from catalog.services import create_reason
    from histology.services import gross_part
    from requisitions.models import Decision

    if view.phone:
        page.set_viewport_size({"width": 360, "height": 844})
    supervisor = get_user_model().objects.get(username="demo_supervisor")
    reason = create_reason(
        actor=supervisor, name="Container and form do not match", code="E2E-MISMATCH"
    )
    example = Case.objects.filter(is_demonstration=True).first()
    material = example.parts.order_by("sequence").first()
    received_at = timezone.now() - timedelta(hours=1)
    receipt = accession_case(
        actor=supervisor,
        client=example.client_id,
        patient=example.patient_id,
        case_type=example.case_type_id,
        priority=example.priority_id,
        collected_on=laboratory_date(received_at),
        received_at=received_at,
        received_via="courier",
        parts=[
            {
                "site_text": "Left forearm",
                "procedure": material.procedure_id,
                "fixative": material.fixative_id,
            }
        ],
    )
    record = Case.objects.get(pk=receipt.pk)
    gross_part(
        actor=supervisor,
        case_id=record.pk,
        part_id=record.parts.get().pk,
        description="Synthetic description of received material.",
        submission="entire",
        tissue_kept=False,
        blocks=["Synthetic specimen material"],
    )

    sign_in(page, "demo_client_services", demo.password)
    page.goto(reverse("cases:detail", args=[record.pk]))
    issues = page.get_by_role("region", name="Requisition deficiencies")
    issues.get_by_role("link", name="Record deficiency").click()
    pick(field(page, "Deficiency reason"), label=reason.name)
    pick(field(page, "Type of deficiency"), label="Hold pending a decision")
    field(page, "Internal note").fill("The synthetic organization reported a mismatch.")
    page.get_by_role("button", name="Record deficiency", exact=True).click()
    expect(issues.get_by_text(reason.name, exact=True)).to_be_visible()
    issues.get_by_role("link", name="Record decision").click()
    review = page.get_by_role("region", name="Material to review before rejection")
    expect(review.get_by_role("heading", name="Part A")).to_be_visible()
    expect(review.get_by_role("link", name="Grossing and blocks")).to_be_visible()
    pick(field(page, "Decision"), label="Rejected")
    field(page, "Decision note").fill("All remaining material was rejected after review.")
    field(page, "Condition for the report").fill("The container did not match the requisition.")
    field(page, "Disposition for the report").fill("Material rejected.")
    page.get_by_role("button", name="Record decision", exact=True).click()
    expect(
        page.get_by_text(
            "Review the grossing, blocks and slides before rejection.", exact=True
        ).first
    ).to_be_visible()
    field(page, "I reviewed the grossing, blocks and slides listed above").check()
    page.get_by_role("button", name="Record decision", exact=True).click()
    expect(
        page.get_by_text(
            "Rejecting the last material requires explicit cancellation of the case.", exact=True
        ).first
    ).to_be_visible()
    expect(field(page, "Decision note")).to_have_value(
        "All remaining material was rejected after review."
    )
    problems = []
    _assert_layout(page, "Review of terminal rejection", view.phone, problems)
    field(page, "Reject all remaining material and cancel this case").check()
    page.get_by_role("button", name="Record decision", exact=True).click()
    expect(issues.get_by_text("Rejected", exact=True)).to_be_visible()
    expect(issues.get_by_role("link", name="Record decision")).to_have_count(0)
    assert Case.objects.get(pk=record.pk).cancelled_at
    assert Decision.objects.get(deficiency__case=record).reviewed_material
    assert not problems, "\n".join(problems)


def test_recheck_after_a_second_tab_withdraws_an_authorization(page, demo, view):
    from accounts.models import User
    from requisitions import services
    from requisitions.models import OralRequest
    from requisitions.seed import RECENT
    from requisitions.tests.helpers import authorizing

    request = OralRequest.objects.get(case__submitter_reference=RECENT)
    args = authorizing(User.objects.get(username="demo_client_services"), request)
    args["files"] *= 2
    first, second = services.attach_authorization(**args)
    sign_in(page, "demo_supervisor", demo.password)
    confirm = "I checked the patient and the authorization to withdraw"

    def review(tab, file):
        tab.goto(
            reverse(
                "requisitions:authorization-withdraw",
                args=[request.case_id, request.pk, file.pk],
            )
        )
        field(tab, "Reason for withdrawal").fill("Duplicate synthetic page.")
        field(tab, confirm).check()
        return tab.get_by_role("button", name="Withdraw authorization", exact=True)

    submit = review(page, first)
    expect(page.get_by_text("Authorization 2", exact=True)).to_be_visible()
    with page.context.new_page() as other:
        review(other, second).click()
        expect(other.get_by_text("Authorization withdrawn.")).to_be_visible()

    submit.press("Enter")
    expect(page.get_by_text("This page is out of date.", exact=False)).to_be_visible()
    expect(page.get_by_text("This is the last active authorization.", exact=False)).to_be_visible()
    expect(page.get_by_text("Authorization 2", exact=True)).to_have_count(0)
    expect(field(page, "Reason for withdrawal")).to_have_value("Duplicate synthetic page.")
    expect(field(page, confirm)).not_to_be_checked()
    problems = []
    _assert_layout(page, "Stale authorization withdrawal", view.phone, problems)
    assert not problems
    first.refresh_from_db()
    assert not first.is_withdrawn
    field(page, confirm).press("Space")
    submit.press("Enter")
    expect(page.locator("#oral-request").get_by_text("Pending", exact=True)).to_be_visible()
    assert not page.console_errors
