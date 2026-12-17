"""Assign cases to pathologists and work them from the Worklist (the signout app), in the browser:
a supervisor assigns a case ready for review from Unassigned cases, the pathologist finds it first
in the worklist and filters it by stage, a colleague takes it over with a reason, a pathologist
takes an unassigned case from the row, a stale Assign form is refused with what was typed kept,
the patient's name is revealed only to holders of Can view patient information, and the pages fit
a phone (dark) and a desktop (light). Synthetic data only."""

import re
from datetime import timedelta

import pytest
from helpers import field, make_user, pick, sign_in
from playwright.sync_api import Page, expect
from test_phone_layout import check as phone_check

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "e2e-assignment-password-5582!"
DESKTOP_WIDE = {"width": 1280, "height": 860}
PHONE = {"width": 390, "height": 844}
LAYOUTS = [
    pytest.param((PHONE, "dark"), id="phone-dark"),
    pytest.param((DESKTOP_WIDE, "light"), id="desktop-light"),
]
READY_TEXT = "Ready for review"


# --- Fixture data, through the domain services --------------------------------------------------


def label(user) -> str:
    """The name the pages give an account: first and last name."""
    return f"{user.first_name} {user.last_name}"


def choice(user) -> str:
    """The name a pathologist picker offers: the name and the username, which tells apart two
    people of the same name."""
    return f"{label(user)} ({user.username})"


def form_heading(page: Page, title: str):
    """The title of a form page: its h1, or the shared form dialog's heading when the page opens
    in the dialog."""
    return (
        page.locator("h1, #vr-form-title")
        .filter(has_text=re.compile("^" + re.escape(title) + "$"))
        .first
    )


def pathologist(username: str, *, viewer: bool = False):
    from django.contrib.auth.models import Permission

    person = make_user(username, PASSWORD, "pathologist")
    if viewer:
        person.user_permissions.add(
            Permission.objects.get(
                codename="view_patient_information", content_type__app_label="accounts"
            )
        )
    return person


def accession(reference: str, *, ready: bool):
    """A synthetic case of one part for a demonstration patient. A ready case has its part grossed
    with submission "none" and no blocks: with no slide to wait for, it is Ready for review."""
    from django.utils import timezone

    from accounts.models import User
    from cases.models import Case
    from cases.services import accession_case
    from catalog.models import CaseType, Fixative, Priority, Procedure
    from clients.models import Client
    from histology.services import gross_part
    from patients.models import Patient

    received = timezone.now() - timedelta(hours=2)
    created = accession_case(
        actor=User.objects.get(username="demo_client_services"),
        client=Client.objects.get(account_number="EXDERM"),
        case_type=CaseType.objects.get(code="SURG"),
        priority=Priority.objects.get(code="ROUTINE"),
        patient=Patient.objects.order_by("pk").first(),
        submitter_reference=reference,
        collected_on=timezone.localdate(received),
        received_at=received,
        received_via="courier",
        parts=[
            {
                "site_text": "Skin, left forearm",
                "procedure": Procedure.objects.get(code="PUNCH"),
                "fixative": Fixative.objects.get(code="NBF"),
            }
        ],
    )
    case = Case.objects.get(pk=created.pk)
    if ready:
        assistant = User.objects.get(username="demo_pathologists_assistant")
        for part in case.parts.order_by("sequence"):
            gross_part(
                actor=assistant,
                case_id=case.pk,
                part_id=part.pk,
                description="Received in formalin, examined grossly only.",
                submission="none",
                tissue_kept=True,
                blocks=[],
            )
    return case


def give(case, person, *, seen=None, reason=""):
    """Assign `case` to `person` as the demonstration supervisor, the way the page does."""
    from accounts.models import User
    from signout.services import assign_case

    return assign_case(
        actor=User.objects.get(username="demo_supervisor"),
        case_id=case.pk,
        pathologist=person.pk,
        seen=seen,
        reason=reason,
    )


def current_assignment(case):
    from signout.models import Assignment

    return Assignment.objects.get(case=case, replaced_by__isnull=True)


def switch_to(page: Page, username: str, password: str) -> None:
    page.context.clear_cookies()
    sign_in(page, username, password)


def open_from_menu(page: Page, item: str, heading: str) -> None:
    """Open a page from the Records section of the main menu (the drawer, on a phone)."""
    nav = page.locator("#vr-nav")
    if not nav.is_visible():
        page.get_by_role("navigation", name="Quick actions").get_by_role(
            "button", name="Menu"
        ).click()
    nav.get_by_role("link", name=item, exact=True).click()
    expect(page.get_by_role("heading", level=1, name=heading)).to_be_visible()


OVERFLOW = "() => document.documentElement.scrollWidth - window.innerWidth"


def check(page: Page, where: str, problems: list) -> None:
    """No sideways scrolling at any width; a phone's controls are also at least 44 px tall."""
    if page.viewport_size["width"] < 576:
        phone_check(page, where, problems)
    elif page.evaluate(OVERFLOW) > 0:
        problems.append(f"{where}: page scrolls sideways")


def thumb(control, size, name: str) -> None:
    """The primary action sits in the thumb bar: the bottom quarter of the screen, 44 px tall."""
    box = control.bounding_box()
    assert box["y"] > size["height"] * 0.75 and box["height"] >= 44, (name, box)


def rows(page: Page):
    return page.locator("table.vr-table tbody tr")


def row_of(page: Page, case):
    return rows(page).filter(has=page.get_by_role("link", name=case.number, exact=True))


# --- 1. A supervisor assigns a ready case --------------------------------------------------------


def test_a_supervisor_assigns_a_ready_case(page: Page, demo):
    ready = accession("E2E-ASSIGN-READY", ready=True)
    accession("E2E-ASSIGN-HISTOLOGY", ready=False)
    first = pathologist("e2e_assign_first")

    sign_in(page, "demo_supervisor", demo.password)
    open_from_menu(page, "Unassigned cases", "Unassigned cases")
    # Cases ready for review come first, then those still in histology.
    expect(rows(page).first).to_contain_text(READY_TEXT)
    mine = row_of(page, ready)
    expect(mine).to_contain_text(READY_TEXT)
    expect(mine).to_contain_text("Not assigned")
    # A supervisor assigns; only a pathologist takes from the row.
    expect(mine.get_by_role("button", name="Take", exact=True)).to_have_count(0)

    page.get_by_role("link", name=ready.number, exact=True).click()
    expect(
        page.get_by_role("heading", level=1, name=re.compile(re.escape(ready.number)))
    ).to_be_visible()
    expect(page.get_by_role("region", name="Pathologist")).to_contain_text(
        "No pathologist is assigned yet."
    )
    page.get_by_role("link", name="Assign", exact=True).first.click()
    expect(form_heading(page, f"Assign {ready.number}")).to_be_visible()
    pick(field(page, "Pathologist"), label=choice(first))
    page.get_by_role("button", name="Assign", exact=True).click()

    expect(page.get_by_text(f"Assigned to {label(first)}.")).to_be_visible()
    expect(page.get_by_role("region", name="Pathologist")).to_contain_text(label(first))
    history = page.get_by_role("region", name="Assignment history")
    expect(history).to_contain_text(f"Assigned to {label(first)}")
    assert current_assignment(ready).pathologist_id == first.pk

    open_from_menu(page, "Unassigned cases", "Unassigned cases")
    expect(row_of(page, ready)).to_have_count(0)
    assert page.console_errors == []


# --- 2. The pathologist's worklist ---------------------------------------------------------------


def test_the_worklist_puts_ready_cases_first_and_filters_by_stage(page: Page, demo):
    first = pathologist("e2e_worklist_first")
    # The case still in histology is older and assigned first; the ready case still comes first.
    waiting = accession("E2E-WORKLIST-HISTOLOGY", ready=False)
    ready = accession("E2E-WORKLIST-READY", ready=True)
    give(waiting, first)
    give(ready, first)

    sign_in(page, first.username, PASSWORD)
    open_from_menu(page, "Worklist", "Worklist")
    expect(rows(page)).to_have_count(2)
    expect(rows(page).nth(0)).to_contain_text(ready.number)
    expect(rows(page).nth(0)).to_contain_text(READY_TEXT)
    expect(rows(page).nth(1)).to_contain_text(waiting.number)
    expect(rows(page).nth(1)).not_to_contain_text(READY_TEXT)

    stage = field(page, "Stage")
    if not stage.is_visible():  # on a phone the filters open from one button
        page.get_by_role("button", name=re.compile("^Filter and sort")).click()
        stage = field(page.get_by_role("dialog", name="Filter and sort"), "Stage")
    pick(stage, label=READY_TEXT)
    apply_filter = page.get_by_role("button", name="Apply").filter(visible=True)
    if apply_filter.count():
        apply_filter.first.click()
    expect(page).to_have_url(re.compile(r"group=ready"))
    expect(rows(page)).to_have_count(1)
    expect(rows(page).first).to_contain_text(ready.number)
    expect(page.get_by_text(waiting.number, exact=True)).to_have_count(0)
    assert page.console_errors == []


# --- 3. A second pathologist takes a case over ---------------------------------------------------


def test_a_pathologist_takes_a_case_over_with_a_reason(page: Page, demo):
    first = pathologist("e2e_takeover_first")
    second = pathologist("e2e_takeover_second")
    case = accession("E2E-TAKEOVER-READY", ready=True)
    give(case, first)

    sign_in(page, second.username, PASSWORD)
    page.goto(f"/review/cases/{case.pk}/")
    expect(page.get_by_role("region", name="Pathologist")).to_contain_text(label(first))
    page.get_by_role("link", name="Take over", exact=True).first.click()
    expect(form_heading(page, f"Take over {case.number}")).to_be_visible()
    # The reason is required: nothing is saved without it.
    page.get_by_role("button", name="Take over", exact=True).click()
    expect(page.get_by_text("This field is required.")).to_be_visible()
    assert current_assignment(case).pathologist_id == first.pk
    field(page, "Reason for reassigning").fill("Specialty review: dermatopathology.")
    page.get_by_role("button", name="Take over", exact=True).click()

    expect(page.get_by_text("You took over this case.")).to_be_visible()
    expect(page.get_by_role("region", name="Pathologist")).to_contain_text(f"{label(second)} (you)")
    history = page.get_by_role("region", name="Assignment history")
    expect(history).to_contain_text(f"Taken over by {label(second)}")
    expect(history).to_contain_text("Specialty review: dermatopathology.")
    expect(history).to_contain_text(f"Assigned to {label(first)}")
    assert current_assignment(case).pathologist_id == second.pk

    switch_to(page, first.username, PASSWORD)
    open_from_menu(page, "Worklist", "Worklist")
    expect(row_of(page, case)).to_have_count(0)
    expect(page.get_by_text("No cases assigned to you")).to_be_visible()


# --- 4. Take an unassigned case from its row -----------------------------------------------------


def test_a_pathologist_takes_an_unassigned_case_from_the_row(page: Page, demo):
    person = pathologist("e2e_take_row")
    case = accession("E2E-TAKE-ROW", ready=True)

    sign_in(page, person.username, PASSWORD)
    open_from_menu(page, "Unassigned cases", "Unassigned cases")
    row_of(page, case).get_by_role("button", name="Take", exact=True).click()
    expect(page.get_by_text("You took this case.")).to_be_visible()
    expect(page).to_have_url(re.compile(r"/review/unassigned/"))
    expect(row_of(page, case)).to_have_count(0)
    assignment = current_assignment(case)
    assert assignment.pathologist_id == person.pk and assignment.taken

    open_from_menu(page, "Worklist", "Worklist")
    expect(row_of(page, case)).to_contain_text(READY_TEXT)
    page.get_by_role("link", name=case.number, exact=True).click()
    expect(page.get_by_role("region", name="Assignment history")).to_contain_text(
        f"Taken by {label(person)}"
    )


# --- 5. A stale page ------------------------------------------------------------------------------


def test_a_stale_assign_form_saves_nothing_and_keeps_what_was_typed(page: Page, demo):
    from signout.models import Assignment

    first = pathologist("e2e_stale_first")
    second = pathologist("e2e_stale_second")
    third = pathologist("e2e_stale_third")
    case = accession("E2E-STALE-READY", ready=True)
    give(case, first)

    sign_in(page, "demo_supervisor", demo.password)
    page.goto(f"/review/cases/{case.pk}/assign/")
    expect(form_heading(page, f"Reassign {case.number}")).to_be_visible()
    reason = "Balancing the workload this week."
    field(page, "Reason for reassigning").fill(reason)
    pick(field(page, "Pathologist"), label=choice(third))

    # A colleague reassigns the case from another page while this form is open.
    other = page.context.new_page()
    other.goto(f"/review/cases/{case.pk}/assign/")
    pick(field(other, "Pathologist"), label=choice(second))
    field(other, "Reason for reassigning").fill("Leave.")
    other.get_by_role("button", name="Reassign", exact=True).click()
    expect(other.get_by_text(f"Reassigned to {label(second)}.")).to_be_visible()
    other.close()

    page.get_by_role("button", name="Reassign", exact=True).click()
    expect(form_heading(page, f"Reassign {case.number}")).to_be_visible()
    moved = page.locator("li").filter(
        has_text=re.compile(
            "assignment changed after this page was drawn: "
            rf".*assigned it to {re.escape(label(second))}"
        )
    )
    expect(moved).to_be_visible()
    expect(moved).to_contain_text("Nothing was saved")
    expect(field(page, "Reason for reassigning")).to_have_value(reason)
    # Nothing was saved: the case is still the colleague's, with two assignments.
    assert Assignment.objects.filter(case=case).count() == 2
    assert current_assignment(case).pathologist_id == second.pk

    # The form is drawn again against what the case now says: saving again works.
    pick(field(page, "Pathologist"), label=choice(third))
    page.get_by_role("button", name="Reassign", exact=True).click()
    expect(page.get_by_text(f"Reassigned to {label(third)}.")).to_be_visible()
    assert current_assignment(case).pathologist_id == third.pk


# --- 6. The patient's name ------------------------------------------------------------------------


def test_the_patient_name_is_revealed_only_to_those_who_may_see_it(page: Page, demo):
    viewer = pathologist("e2e_reveal_viewer", viewer=True)
    plain = pathologist("e2e_reveal_plain")
    case = accession("E2E-REVEAL-READY", ready=True)
    give(case, viewer)
    other = accession("E2E-REVEAL-PLAIN", ready=True)
    give(other, plain)

    sign_in(page, viewer.username, PASSWORD)
    open_from_menu(page, "Worklist", "Worklist")
    row = row_of(page, case)
    expect(page.get_by_role("columnheader", name="Patient name")).to_be_visible()
    expect(row).not_to_contain_text(case.patient.family_name)
    row.get_by_role("button", name=re.compile("^Reveal")).click()
    expect(row.locator(f"#patient-name-{case.pk}")).to_contain_text(case.patient.family_name)

    switch_to(page, plain.username, PASSWORD)
    open_from_menu(page, "Worklist", "Worklist")
    expect(row_of(page, other)).to_have_count(1)
    expect(page.get_by_role("button", name=re.compile("^Reveal"))).to_have_count(0)
    expect(page.get_by_role("columnheader", name="Patient name")).to_have_count(0)
    page.goto(f"/review/cases/{other.pk}/")
    expect(page.get_by_role("button", name=re.compile("^Reveal"))).to_have_count(0)
    assert page.console_errors == []


# --- 7. Phone and desktop -------------------------------------------------------------------------


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_worklist_and_the_review_page_fit_the_screen(page: Page, demo, layout):
    size, theme = layout
    phone = size["width"] < 576
    page.set_viewport_size(size)
    page.emulate_media(color_scheme=theme)
    person = pathologist("e2e_layout_pathologist", viewer=True)
    ready = accession("E2E-LAYOUT-READY", ready=True)
    waiting = accession("E2E-LAYOUT-HISTOLOGY", ready=False)
    spare = accession("E2E-LAYOUT-SPARE", ready=True)
    give(ready, person)
    give(waiting, person)
    problems = []

    sign_in(page, person.username, PASSWORD)
    open_from_menu(page, "Worklist", "Worklist")
    expect(rows(page)).to_have_count(2)
    if phone:
        # Each row is stacked: its headers become labels in the cells.
        expect(page.locator("table.vr-table > thead")).to_be_hidden()
        expect(rows(page).first.locator("[data-vr-label='Status']")).to_be_visible()
    else:
        expect(page.get_by_role("columnheader", name="Status")).to_be_visible()
    check(page, "Worklist", problems)
    open_from_menu(page, "Unassigned cases", "Unassigned cases")
    check(page, "Unassigned cases", problems)

    # The review page of the pathologist's own case.
    page.goto(f"/review/cases/{ready.pk}/")
    expect(
        page.get_by_role("heading", level=1, name=re.compile(re.escape(ready.number)))
    ).to_be_visible()
    check(page, "Review page", problems)
    expect(page.get_by_role("region", name="Pathologist")).to_contain_text(f"{label(person)} (you)")

    # The supervisor's primary action is Assign.
    switch_to(page, "demo_supervisor", demo.password)
    page.goto(f"/review/cases/{spare.pk}/")
    assign = page.get_by_role("link", name="Assign", exact=True).first
    expect(assign).to_be_visible()
    check(page, "Review page as supervisor", problems)
    if phone:
        thumb(assign, size, "Assign")
    assign.click()
    expect(form_heading(page, f"Assign {spare.number}")).to_be_visible()
    check(page, "Assign form", problems)
    assert not problems, "\n".join(problems)

    # A pathologist's primary action on an unassigned case is Take this case.
    switch_to(page, person.username, PASSWORD)
    page.goto(f"/review/cases/{spare.pk}/")
    take = page.get_by_role("button", name="Take this case", exact=True).first
    expect(take).to_be_visible()
    check(page, "Review page of an unassigned case", problems)
    assert not problems, "\n".join(problems)
    if phone:
        thumb(take, size, "Take this case")
    assert page.console_errors == []


# --- 8. Review round 1: the phone's primary action and the unassigned grid ------------------------


@pytest.mark.parametrize("who", ["assigner", "unassigned", "colleague"])
def test_the_review_pages_main_action_sits_in_the_phone_thumb_bar(page: Page, demo, who):
    """Assign for those who assign, Take this case on a case nobody has, Take over on a
    colleague's case: whichever is the page's one primary action is in the thumb bar."""
    holder = pathologist(f"e2e_thumb_holder_{who}")
    reader = pathologist(f"e2e_thumb_reader_{who}")
    case = accession(f"E2E-THUMB-{who.upper()}", ready=True)
    if who == "colleague":
        give(case, holder)
    name = {"assigner": "Assign", "unassigned": "Take this case", "colleague": "Take over"}[who]
    username = "demo_supervisor" if who == "assigner" else reader.username
    password = demo.password if who == "assigner" else PASSWORD
    page.set_viewport_size(PHONE)
    page.emulate_media(color_scheme="dark")
    sign_in(page, username, password)
    page.goto(f"/review/cases/{case.pk}/")
    actions = page.locator(".vr-page-actions")
    control = actions.get_by_role("link", name=name, exact=True).or_(
        actions.get_by_role("button", name=name, exact=True)
    )
    expect(control).to_have_count(1)
    thumb(control, PHONE, name)


@pytest.mark.parametrize("who", ["demo_supervisor", "pathologist"])
def test_the_unassigned_grid_offers_columns_on_a_phone(page: Page, demo, who):
    """The pathologist's table has an Actions column too: every header has a column id, so the
    grid starts and offers Columns."""
    accession("E2E-COLUMNS-READY", ready=True)
    if who == "pathologist":
        person = pathologist("e2e_columns_pathologist")
        username, password = person.username, PASSWORD
    else:
        username, password = who, demo.password
    page.set_viewport_size(PHONE)
    sign_in(page, username, password)
    page.goto("/review/unassigned/")
    expect(page.locator("table[data-vr-grid]")).to_have_attribute("data-vr-grid-ready", "true")
    page.get_by_role("button", name="Filter and sort").click()
    expect(page.locator('button[data-vr-columns-for="signout.unassigned"]')).to_be_visible()
