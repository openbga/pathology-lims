"""Custody and location editing on the seeded bench and case pages."""

import pytest
from django.urls import reverse
from helpers import field, native_select, pick
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_phone_layout import check
from test_stations import example

from accounts.models import User
from core.lookups import staff_label
from custody.models import Location
from custody.tests.helpers import edit
from stations.tests.helpers import target

pytestmark = pytest.mark.django_db(transaction=True)


def test_check_move_and_correct_material(page, sign_in_as, view):
    sign_in_as("supervisor")
    case = example(1)
    block = case.parts.get(sequence=1).blocks.get(number=1)
    bench = Location.objects.get(code="DEMO-GROSS")
    cabinet = Location.objects.get(code="DEMO-CABINET")
    label = f"{case.number}-A1"
    page.goto(reverse("stations:check", kwargs=target(case, "embedding", block)))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    identifier = field(page, "Identifier")
    expect(identifier).to_be_focused()

    location = field(page, "Verify at location")
    expect(native_select(location)).to_have_value("")
    pick(location, label=str(bench))
    identifier.fill(label)
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text(f"Verified at {bench} by")
    expect(identifier).to_be_focused()
    expect(identifier).to_have_value("")
    expect(native_select(location)).to_have_value("")

    identifier.fill(label)
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Match")
    expect(page.locator("#scan-result")).not_to_contain_text("Verified at")
    expect(identifier).to_be_focused()

    page.goto(reverse("cases:detail", args=[case.pk]))
    page.get_by_role("link", name=f"Custody history for {label}", exact=True).click()
    expect(page.get_by_role("heading", level=1, name="Custody history")).to_be_visible()
    current = page.locator("#main").get_by_role("region", name="Current custody")
    expect(current).to_contain_text(str(bench))
    expect(page.get_by_role("region", name="Recorded events")).to_contain_text("Embedding")
    if view.phone:
        problems = []
        check(page, "Custody history", problems)
        assert not problems, problems
    open_help(page)
    assert help_id(page) == "custody-history"
    page.get_by_role("button", name="Close documentation").click()
    page.get_by_role("link", name="Record handling", exact=True).click()
    dialog = page.get_by_role("dialog", name="Record handling")
    pick(field(dialog, "Destination"), label=str(cabinet))
    receiver = User.objects.get(username="demo_histotechnologist")
    pick(field(dialog, "Receiving staff member"), label=staff_label(receiver))
    dialog.get_by_role("button", name="Record handling", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(current).to_contain_text(str(cabinet))
    expect(current).to_contain_text(receiver.get_full_name())
    handled = current.locator("time").get_attribute("datetime")

    page.get_by_role("link", name="Correct handling", exact=True).click()
    dialog = page.get_by_role("dialog", name="Correct handling")
    pick(field(dialog, "Corrected location"), label="Unknown")
    field(dialog, "Reason for correction").fill("The destination was entered in error.")
    dialog.get_by_role("button", name="Record correction", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(current).to_contain_text("Unknown")
    expect(current).to_contain_text(receiver.get_full_name())
    expect(current.locator("time")).to_have_attribute("datetime", handled)
    history = page.get_by_role("region", name="Recorded events")
    expect(history).to_contain_text("Corrects event")
    expect(history).to_contain_text("The destination was entered in error.")
    assert not page.console_errors


def test_retiring_a_location_rejects_a_pending_scan(page, sign_in_as):
    sign_in_as("supervisor")
    case = example(1)
    block = case.parts.get(sequence=1).blocks.get(number=1)
    place = Location.objects.get(code="DEMO-CABINET")
    url = reverse("stations:check", kwargs=target(case, "embedding", block))
    page.goto(url)
    pick(field(page, "Verify at location"), label=str(place))

    other = page.context.new_page()
    other.goto(reverse("custody:location-list"))
    other.get_by_role("link", name=place.name, exact=True).click()
    dialog = other.get_by_role("dialog", name="Edit location")
    field(dialog, "Active").uncheck()
    field(dialog, "Reason for change").fill("Moved this demonstration cabinet.")
    dialog.get_by_role("button", name="Save changes", exact=True).click()
    expect(
        other.get_by_role("row", name=f"{place.name} {place.code} Storage Retired")
    ).to_be_visible()
    other.close()

    identifier = field(page, "Identifier")
    identifier.fill(f"{case.number}-A1")
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Work changed")
    expect(native_select(field(page, "Verify at location"))).to_have_value("")
    expect(page.locator(f"select[name=location_id] option[value='{place.pk}']")).to_have_count(0)
    expect(identifier).to_be_focused()
    identifier.fill(f"{case.number}-A1")
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Match")
    expect(page.locator("#scan-result")).not_to_contain_text("Verified at")

    supervisor = User.objects.get(username="demo_supervisor")
    for remaining in Location.objects.filter(is_active=True):
        edit(supervisor, remaining, is_active=False)
    page.goto(url)
    expect(page.locator("#id_location_id_helptext")).to_contain_text("No active internal locations")
    identifier.fill(f"{case.number}-A1")
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("Match")
    page.goto(reverse("custody:history", args=[case.pk, "block", block.pk]))
    expect(page.get_by_role("heading", level=1, name="Custody history")).to_be_visible()
    expect(page.get_by_text("No active locations", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Record handling", exact=True)).to_have_count(0)
