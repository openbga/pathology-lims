"""Reach the receipt label picker and issue and reprint with the keyboard."""

import pytest
from django.urls import reverse
from helpers import field, sign_in
from playwright.sync_api import expect
from test_keyboard_focus import assert_focus_ring
from test_labels import check_phone_print_controls, print_button
from test_report_addenda import check_layout

from cases.tests.conftest import *  # noqa: F403 - ordinary accession data and roles
from cases.tests.conftest import PASSWORD
from consultations.tests.arrivals import MARKING, REFERENCE
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import consultation_type as consultation_type
from consultations.tests.conftest import receiving_location as receiving_location
from consultations.tests.conftest import referring_lab as referring_lab
from consultations.tests.conftest import referring_pathologist as referring_pathologist
from consultations.tests.conftest import referring_site as referring_site
from histology.tests.helpers import accession_case
from labels.models import LabelIssue
from labels.tests.helpers import configure

pytestmark = pytest.mark.django_db(transaction=True)


def keyboard_pdf(page, path, submit):
    with page.expect_response(
        lambda response: response.request.method == "POST" and response.url.endswith(path)
    ) as event:
        submit.press("Enter")
    response = event.value
    assert response.status == 200
    assert response.headers["content-type"] == "application/pdf"
    assert "no-store" in response.headers["cache-control"]


def test_outside_slide_label_keyboard_and_layout(
    page,
    view,
    accessioner,
    histotechnologist,
    supervisor,
    consultation_args,
):
    case = accession_case(actor=accessioner, **consultation_args())
    identifier = f"{case.number}-A-1"
    case_url = reverse("cases:detail", args=[case.pk])
    picker = reverse("labels:print", args=[case.pk, "slide"])
    configure(supervisor, "slide")
    sign_in(page, histotechnologist.username, PASSWORD)
    page.goto(case_url)
    receipt = page.get_by_role("region", name="Outside consultation")
    expect(receipt.get_by_role("link", name="Print container labels")).to_have_count(0)
    link = receipt.get_by_role("link", name="Print slide labels")
    assert_focus_ring(link)
    link.press("Enter")
    main = page.get_by_role("main")
    expect(
        main.get_by_role("heading", level=1, name=f"Slide labels · {case.number}")
    ).to_be_visible()
    expect(main.get_by_role("cell", name="External")).to_be_visible()
    expect(main).to_contain_text("External means the slide arrived without a local stain request.")
    for private in (REFERENCE, MARKING.strip(), case.patient.family_name):
        expect(main).not_to_contain_text(private)
    submit = print_button(page)
    selected = main.get_by_role("checkbox", name=f"Select {identifier}")
    check_layout(page, view, "Outside slide labels", primary=submit)
    if view.phone:
        problems = []
        check_phone_print_controls(page, view, problems)
        assert not problems
    selected.focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    expect(selected).to_be_focused()
    assert selected.evaluate("el => getComputedStyle(el).boxShadow !== 'none'")
    selected.press("Space")
    expect(selected).to_be_checked()
    keyboard_pdf(page, picker, submit)
    page.goto(picker)
    expect(main.get_by_text(f"First issue · {identifier}")).to_be_visible()
    selected.press("Space")
    submit.press("Enter")
    reason = field(page, "Reprint reason")
    expect(reason).to_be_focused()
    expect(selected).to_be_checked()
    reason_text = "Replace a label that tore."
    reason.fill(reason_text)
    keyboard_pdf(page, picker, submit)
    page.goto(picker)
    expect(main.get_by_text(f"Reprint · {identifier}")).to_be_visible()
    expect(main.get_by_text(reason_text, exact=True)).to_be_visible()
    expect(main.get_by_role("link", name="Case page", exact=True)).to_have_attribute(
        "href", case_url
    )
    assert list(LabelIssue.objects.order_by("ordinal").values_list("ordinal", "pages")) == [
        (1, 1),
        (2, 1),
    ]
    assert not page.console_errors
