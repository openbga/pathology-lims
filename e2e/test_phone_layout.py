"""Phone use (docs/ui-standards.md section 13) on every frame page: at the narrowest and widest
phone widths there is no horizontal page scrolling and no control under 44px, except links
inside running text (WCAG 2.5.8). Add a page here when you add one to the frame."""

import re

import pytest
from conftest import Lab, View
from helpers import contrast_ratio, grid_search, sign_in
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.django_db(transaction=True)

PHONES = [{"width": 360, "height": 780}, {"width": 430, "height": 900}]
ANONYMOUS = ["/accounts/login/", "/accounts/password/reset/"]
STAFF = [
    "/",
    "/cases/",
    "/cases/new/",
    "/reports/undelivered/",
    "/reports/unopened/",
    "/referrals/send-outs/",
    "/reports/amended/",
    "/clients/",
    "/clients/?active=yes&contacts=none",
    "/clients/{organization}/",
    "/clients/new/",
    "/clients/{organization}/edit/",
    "/clients/{organization}/contacts/new/",
    "/clients/{organization}/sites/new/",
    "/clients/{organization}/timeline/",
    "/lab/profile/",
    "/lab/profile/edit/",
    "/lab/profile/oral-authorization-limit/",
    "/lab/profile/case-delay/",
    "/quality-indicators/",
    "/quality-indicators/{month}/turnaround/",
    "/lab/profile/logo/",
    "/lab/profile/certificates/new/",
    "/lab/contacts/privacy/",
    "/lab/contacts/security/",
    "/lab/security/second-factor/",
    "/lab/security/sessions/portal/",
    "/account/sessions/",
    "/account/sign-ins/",
    "/lab/security/",
    "/lab/announcements/",
    "/lab/announcements/new/",
    "/lab/record-retention/",
    "/lab/scheduled-jobs/",
    "/whats-new/",
    "/import-export/",
    "/import-export/clinicians/",
    "/text-snippets/",
    "/text-snippets/new/",
    "/text-snippets/{snippet}/",
    "/text-snippets/{snippet}/edit/",
    "/text-snippets/{snippet}/retire/",
    "/accounts/password/change/",
    "/accounts/email/",
    "/accounts/2fa/",
]
# The client portal's pages: the portal account's home, and the home of an account narrowed to
# the sites of its organization.
PORTAL = {
    "demo_client": ["/portal/", "/portal/cases/", "/portal/orders/", "/portal/orders/new/"],
    "demo_client_site": ["/portal/", "/portal/cases/"],
}

# Controls a finger must hit. A link is exempt only when it sits in running text.
PROBE = """() => {
  const found = [];
  const inText = el => el.tagName === 'A' && getComputedStyle(el).display === 'inline'
    && !!el.closest('p, td, dd, .vr-facts, .form-text, .vr-form-note, label, .alert, '
      + '.breadcrumb, .vr-change-summary');
  const controls = 'a[href], button, '
    + 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), '
    + 'select:not(.tomselected), textarea, summary, .ts-wrapper, .form-check-label';
  for (const el of document.querySelectorAll(controls)) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(el).visibility === 'hidden') continue;
    if (el.closest('[hidden], .visually-hidden, .visually-hidden-focusable, .d-none')) continue;
    if (el.matches('input.tomselected, .ts-control input') || inText(el)) continue;
    if (r.height < 43.5) {
      const name = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
      const tag = `${el.tagName.toLowerCase()}.${el.className}`;
      found.push(`${tag} "${name.slice(0, 40)}" ${Math.round(r.height)}px`);
    }
  }
  return {overflow: document.documentElement.scrollWidth - window.innerWidth, small: found};
}"""


def check_portal_bar(page: Page, where: str, problems: list):
    """The portal's Home link is a full-height control at the bottom of the screen."""
    home = page.get_by_role("navigation", name="Portal").get_by_role("link", name="Home")
    box = home.bounding_box()
    if box is None or box["height"] < 44:
        problems.append(f"{where}: portal Home link {box}")


def check(page: Page, where: str, problems: list):
    result = page.evaluate(PROBE)
    if result["overflow"] > 0:
        problems.append(f"{where}: page scrolls sideways by {result['overflow']}px")
    problems.extend(f"{where}: {item}" for item in result["small"])


@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_frame_pages_fit_a_phone_with_44px_targets(page: Page, demo: Lab, phone):
    from django.utils import timezone

    from cases.days import laboratory_date
    from clients.models import Client
    from snippets.models import Snippet, Target

    snippet = Snippet.objects.get(owner__isnull=True, target=Target.COMMENT, code="DEMO-NOTE").pk
    organization = Client.objects.get(account_number="EXDERM").pk
    month = laboratory_date(timezone.now()).strftime("%Y-%m")
    page.set_viewport_size(phone)
    problems = []
    for url in ANONYMOUS:
        page.goto(url)
        check(page, url, problems)

    sign_in(page, "demo_admin", demo.password)
    for url in STAFF:
        page.goto(url.format(organization=organization, snippet=snippet, month=month))
        check(page, url, problems)

    # Surfaces that open over a page: the navigation drawer, page help and a form dialog.
    page.goto("/clients/")
    page.get_by_role("navigation", name="Quick actions").get_by_role("button", name="Menu").click()
    page.locator("#vr-nav.show").wait_for()
    check(page, "navigation drawer", problems)
    page.keyboard.press("Escape")
    page.locator("#vr-nav.show").wait_for(state="detached")
    page.locator("[data-vr-documentation-toggle]").first.click()
    page.locator("#vr-documentation").wait_for()
    check(page, "page help", problems)
    page.get_by_role("button", name="Close documentation").click()
    page.goto(f"/clients/{organization}/")
    page.get_by_role("link", name="Edit organization").click()
    page.get_by_role("dialog").get_by_role("button", name="Save changes").wait_for()
    check(page, "form dialog", problems)

    for username, urls in PORTAL.items():
        page.context.clear_cookies()
        sign_in(page, username, demo.password)
        for url in urls:
            page.goto(url)
            check(page, f"{url} as {username}", problems)
        check_portal_bar(page, f"{username}", problems)

    assert not problems, "\n".join(problems)


# Correlation needs issued reports. test_correlation_pages supplies them through the ordinary
# signature workflow and checks both list routes against the same phone layouts.
CORRELATION_LISTS = ("/cytology/correlation/?queue=open", "/cytology/correlation/?queue=all")


# Every list page of the frame (one with a filter toolbar). Add a list here when you add one.
DEMO_LISTS = [
    "/portal/cases/",
    "/portal/orders/",
    "/portal-orders/",
    "/outages/",
    "/external-systems/",
    "/outbound/",
    "/outbound/targets/",
    "/reportable/",
    "/reportable/lists/",
    "/cases/deficiencies/",
    "/cases/deficiencies/holds/",
    "/cases/oral-requests/",
    "/cytology/screening/",
    "/cytology/screening/?queue=gynecology",
    "/cytology/rescreening/?queue=waiting",
    "/cytology/rescreening/?queue=changed",
    "/quality-indicators/{month}/open/all/?days=20&at={at}",
    "/cases/delayed/in_histology/?days=20&received_before={before}",
    "/reports/undelivered/",
    "/reports/unopened/",
    "/referrals/send-outs/",
    "/reports/outstanding-findings/",
    "/reports/outstanding-findings/?scope=clinical",
    "/reports/amended/",
    "/reports/amendments/",
    "/reports/clinical-to-sign/",
    "/clients/",
    "/custody/locations/",
    "/archive/",
    "/archive/loans/",
    "/archive/disposals/",
    "/archive/disposals/due/",
    "/referrals/laboratories/",
    "/processing/",
    "/stain-runs/",
    "/stain-runs/repeat/",
    "/stain-runs/lots/",
    "/text-snippets/",
    "/lab/announcements/",
    *(
        f"/reference-data/{prefix}/"
        for prefix in (
            "case-types",
            "procedures",
            "fixatives",
            "priorities",
            "sex-values",
            "stains",
            "clinical-tests",
            "clinical-sections",
            "specimen-types",
            "units",
            "marker-choices",
            "marker-panels",
            "gynecology-choices",
            "gynecology-authority",
            "report-templates",
            "amendment-categories",
        )
    ),
    "/code-systems/",
]
UNCODED = "/coding/uncoded/"
LISTS = (UNCODED, *DEMO_LISTS, *CORRELATION_LISTS)
THUMBBAR = 64  # the phone bottom bar, --vr-thumbbar-height
SHEET = "Filter and sort"


def filter_button(page: Page):
    return page.get_by_role("button", name=re.compile(rf"^{SHEET}"))


def open_filter_sheet(page: Page):
    filter_button(page).click()
    sheet = page.get_by_role("dialog", name=SHEET)
    expect(sheet).to_be_visible()
    expect(sheet).not_to_have_class(re.compile(r"\bshowing\b"))  # opened; focus has moved in
    expect(sheet).to_be_focused()
    return sheet


def check_sort_filter_sheet(page: Page, url, phone, problems, *, private=False):
    button = filter_button(page)
    expect(button).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "false")
    assert button.bounding_box()["height"] >= 44, url
    # The toolbar, its search box and the table's own sort chips are out of the way.
    expect(grid_search(page, re.compile("^Filter"))).to_be_hidden()
    # The head holds the sort chips, which the sheet copies.
    expect(page.locator("table.vr-table > thead")).to_be_hidden()
    summary = page.locator(".vr-filter-summary")
    expect(summary).to_contain_text("No filters")

    sheet = open_filter_sheet(page)
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(sheet.get_by_role("button", name="Apply")).to_be_visible()
    box = sheet.bounding_box()
    assert box["y"] >= phone["height"] * 0.1, f"{url}: sheet taller than 85% of the screen"
    assert box["y"] + box["height"] >= phone["height"] - 1, f"{url}: sheet not at the bottom"
    check(page, f"{url} filter sheet", problems)
    expect(sheet.get_by_role("searchbox")).to_be_visible()
    expect(sheet.get_by_role("heading", name="Sort by")).to_be_visible()

    # Choosing a sort reloads the list sorted, and the summary says so.
    selector = ".vr-sort-chips button" if private else ".vr-sort-chips a"
    chips = sheet.locator(selector)
    assert chips.count() >= 2, url
    chip = sheet.locator(f"{selector}:not([aria-current])").first
    label = chip.inner_text().strip()
    if private:
        with page.expect_request(f"**{url}") as sorted_request:
            chip.click()
        assert sorted_request.value.method == "POST"
        expect(page).to_have_url(re.compile(f"{url}$"))
    else:
        chip.click()
        expect(page).to_have_url(re.compile(r"[?&]sort="))
    expect(page.locator(".vr-filter-summary")).to_contain_text(f"Sorted by {label}")
    expect(page.locator(".vr-filter-summary")).to_contain_text("No filters")
    sheet = open_filter_sheet(page)
    expect(sheet.locator(f"{selector}[aria-current]")).to_have_text(re.compile(label))

    # Close returns focus to the button, by the Close button and by Escape.
    sheet.get_by_role("button", name=f"Close {SHEET}").click()
    expect(sheet).to_be_hidden()
    expect(filter_button(page)).to_be_focused()
    expect(filter_button(page)).to_have_attribute("aria-expanded", "false")
    open_filter_sheet(page)
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog", name=SHEET)).to_be_hidden()
    expect(filter_button(page)).to_be_focused()


def post_announcement():
    """A row for the announcements list (the demo laboratory posts none)."""
    from django.utils import timezone

    from accounts.models import User
    from core.announcements import save_announcement
    from core.models import Announcement

    save_announcement(
        actor=User.objects.get(username="demo_admin"),
        instance=Announcement(
            title="Synthetic maintenance notice",
            body="The portal restarts on Sunday.",
            show_to_staff=True,
            starts_at=timezone.now(),
        ),
    )


def cancelled_disposal(case):
    """A row for each disposal list (the demo laboratory has none): authorizing the disposal of
    the case's due blocks lists it under Disposals, and cancelling it makes them due again."""
    from accounts.models import User
    from archive.disposals import authorize_disposal, cancel_disposal

    supervisor = User.objects.get(username="demo_supervisor")
    disposal = authorize_disposal(
        actor=supervisor, case_ids=[case.pk], method="Example phone disposal method"
    )
    cancel_disposal(
        actor=supervisor,
        disposal_id=disposal.pk,
        expected_revision=disposal.revision,
        reason="Example phone cancellation",
    )


def check_list_layout(page, url, phone, problems, *, private=False):
    row = page.locator("table.vr-table tbody tr").first
    expect(row).to_be_visible()
    # The first row starts in the first screen, above the thumb bar, with its title showing.
    top = row.bounding_box()["y"]
    if top > phone["height"] - THUMBBAR - 80:
        problems.append(f"{url}: first row starts at {top:.0f}px of {phone['height']}px")
    check(page, url, problems)
    check_sort_filter_sheet(page, url, phone, problems, private=private)


@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_list_rows_come_first_behind_one_filter_and_sort_button(page: Page, demo: Lab, phone):
    """Owner requirement: on a phone the rows come first. The toolbar and the sort row collapse
    behind one "Filter and sort" button that opens a bottom sheet holding the whole toolbar and
    the sort links."""
    from test_amendment_contacts import amended_demo
    from test_archive import pass_retention
    from test_cytology_grossing import add_cell_block, fresh_part

    from accounts.models import User
    from catalog.gynecology import create_choice
    from catalog.report_templates import Item, Kind, Section, create_template
    from catalog.selectors import offered_case_types, offered_marker_stains
    from catalog.services import create_marker_choice, create_marker_panel
    from custody.services import create_location
    from referrals.directory import create_laboratory

    post_announcement()
    add_cell_block(fresh_part(), "Synthetic phone specimen")
    actor = User.objects.get(username="demo_admin")
    location = create_location(
        actor=actor, code="PHONE-OUT", name="Example phone outside", kind="external"
    )
    create_laboratory(
        actor=actor,
        code="PHONE-LAB",
        name="Example phone laboratory",
        address="Example District",
        location_revision_id=location.revisions.get().pk,
    )
    create_choice(actor=actor, kind="adequacy", code="PHONE", wording="Example phone choice")
    create_marker_choice(actor=actor, code="PHONE", name="Example phone result")
    create_marker_panel(
        actor=actor,
        code="PHONE",
        name="Example phone panel",
        member_revision_ids=[offered_marker_stains().first().pk],
    )
    case_type = offered_case_types().exclude(kind="clinical").first()
    create_template(
        actor=actor,
        code="PHONE",
        name="Example phone template",
        protocol_name="",
        edition="",
        case_types={case_type.pk: case_type.revision},
        procedures={},
        sections=[Section("Paper", [Item("Colour", Kind.TEXT, True)])],
    )
    page.set_viewport_size(phone)
    problems = []
    # Signing the only uncoded draft for the delivery lists removes it from this queue.
    signed_in = "demo_admin"
    sign_in(page, signed_in, demo.password)
    page.goto(UNCODED)
    check_list_layout(page, UNCODED, phone, problems)
    pass_retention()
    case, _ = amended_demo(demo.password)
    cancelled_disposal(case)
    from datetime import timedelta

    from django.utils import timezone

    from cases.days import laboratory_date

    now = timezone.now()
    today = laboratory_date(now)
    for pattern in DEMO_LISTS:
        url = pattern.format(
            month=today.strftime("%Y-%m"),
            at=now.isoformat().replace("+00:00", "Z"),
            before=today - timedelta(days=20),
        )
        private = url.startswith("/portal/")
        account = "demo_client" if private else "demo_admin"
        if url in (
            "/reports/amendments/",
            "/reports/clinical-to-sign/",
            "/cytology/rescreening/?queue=changed",
        ):
            account = "demo_pathologist"
        if url == "/reports/outstanding-findings/?scope=clinical":
            account = "demo_histotechnologist"  # the only cases this account can choose
        if url == "/cytology/rescreening/?queue=waiting":
            account = "demo_supervisor"
        if account != signed_in:
            page.context.clear_cookies()
            sign_in(page, account, demo.password)
            signed_in = account
        page.goto(url)
        if url == "/reports/undelivered/":
            expect(page.locator("table.vr-table tbody tr").first).to_contain_text(
                f"{case.number}-R1"
            )
        check_list_layout(page, url, phone, problems, private=private)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("phone", PHONES, ids=lambda size: f"{size['width']}px")
def test_filter_summary_and_count_follow_the_active_filters(page: Page, demo: Lab, phone):
    page.set_viewport_size(phone)
    sign_in(page, "demo_admin", demo.password)
    page.goto("/clients/?active=yes&contacts=none")
    button = filter_button(page)
    expect(button).to_contain_text("2 active")
    summary = page.locator(".vr-filter-summary")
    expect(summary).to_contain_text("Status: Active")
    # The chips row gives way to the summary; the sheet keeps Clear all.
    expect(page.locator(".vr-chips")).to_be_hidden()
    sheet = open_filter_sheet(page)
    sheet.get_by_role("link", name="Clear all").click()
    expect(page).to_have_url(re.compile(r"/clients/$"))
    expect(page.locator(".vr-filter-summary")).to_contain_text("No filters")
    # One line, cut with an ellipsis rather than wrapping.
    height = page.locator(".vr-filter-summary").bounding_box()["height"]
    assert height < 30, height


def colour(page: Page, selector: str, prop: str) -> tuple:
    value = page.locator(selector).first.evaluate("(el, prop) => getComputedStyle(el)[prop]", prop)
    return tuple(int(part) for part in re.findall(r"\d+", value)[:3])


def test_filter_sheet_in_every_view(page: Page, demo: Lab, view: View):
    """The journey in {desktop 1366, phone 390} x {light, dark}: on a desktop the toolbar is
    inline as ever and no sheet is offered; on a phone the sheet opens and stays legible."""
    sign_in(page, "demo_admin", demo.password)
    page.goto("/clients/")
    search = grid_search(page, re.compile("^Filter"))
    if not view.phone:
        expect(search).to_be_visible()
        expect(filter_button(page)).to_be_hidden()
        expect(page.locator(".vr-grid-sheet .vr-sheet-header")).to_be_hidden()
        expect(page.locator("table.vr-table > thead")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") <= view.viewport["width"]
        return
    sheet = open_filter_sheet(page)
    expect(sheet.get_by_role("searchbox")).to_be_visible()
    sheet_bg = colour(page, ".vr-grid-sheet", "backgroundColor")
    for selector, background in (
        (".vr-sheet-title", sheet_bg),
        (".vr-sheet-section-title", sheet_bg),
        (
            ".vr-sort-chips a:not([aria-current])",
            colour(page, ".vr-sort-chips a:not([aria-current])", "backgroundColor"),
        ),
        (
            ".vr-sort-chips a[aria-current]",
            colour(page, ".vr-sort-chips a[aria-current]", "backgroundColor"),
        ),
    ):
        ratio = contrast_ratio(colour(page, selector, "color"), background)
        assert ratio >= 4.5, f"{view.theme}: {selector} {ratio:.2f}:1"
    sheet.get_by_role("button", name=f"Close {SHEET}").click()
    page.goto("/clients/?active=yes&contacts=none")
    summary = contrast_ratio(
        colour(page, ".vr-filter-summary", "color"),
        colour(page, ".vr-table-card", "backgroundColor"),
    )
    assert summary >= 4.5, f"{view.theme}: filter summary {summary:.2f}:1"
    badge = contrast_ratio(
        colour(page, ".vr-filter-count", "color"),
        colour(page, ".vr-filter-count", "backgroundColor"),
    )
    assert badge >= 4.5, f"{view.theme}: count badge {badge:.2f}:1"
