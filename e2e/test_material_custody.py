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
from custody.models import CustodyEvent, Location
from custody.tests.helpers import edit, location, move
from stations.models import Scan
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


def test_correct_the_handler_while_the_cabinet_is_retired(page, sign_in_as, view):
    sign_in_as("supervisor")
    case = example(1)
    block = case.parts.get(sequence=1).blocks.get(number=1)
    supervisor = User.objects.get(username="demo_supervisor")
    receiver = User.objects.get(username="demo_histotechnologist")
    cabinet = Location.objects.get(code="DEMO-CABINET")
    move(supervisor, case, block, cabinet)
    for place in Location.objects.filter(is_active=True):
        edit(supervisor, place, is_active=False)

    page.goto(reverse("custody:history", args=[case.pk, "block", block.pk]))
    expect(page.locator("html")).to_have_attribute("data-bs-theme", view.theme)
    expect(page.get_by_role("link", name="Record handling", exact=True)).to_have_count(0)
    current = page.locator("#main").get_by_role("region", name="Current custody")
    expect(current).to_contain_text(f"{cabinet} (Retired)")
    handled = current.locator("time").get_attribute("datetime")
    page.get_by_role("link", name="Correct handling", exact=True).click()
    dialog = page.get_by_role("dialog", name="Correct handling")
    keep = field(dialog, "Corrected location")
    expect(native_select(keep)).to_have_value(str(cabinet.pk))
    expect(dialog).to_contain_text("Keep current location")
    dialog.locator("[data-vr-documentation-toggle]").click()
    panel = page.locator("#vr-documentation")
    expect(panel).to_be_visible()
    assert help_id(page) == "custody-correction"
    expect(panel.locator("#vr-help-tasks")).to_contain_text("Keep current location")
    panel.get_by_role("button", name="Close documentation", exact=True).click()
    pick(field(dialog, "Corrected staff handler"), label=staff_label(receiver))
    field(dialog, "Reason for correction").fill("Wrong handler recorded.")
    dialog.get_by_role("button", name="Record correction", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(current).to_contain_text(f"{cabinet} (Retired)")
    expect(current).to_contain_text(receiver.get_full_name())
    expect(current.locator("time")).to_have_attribute("datetime", handled)
    expect(page.get_by_role("region", name="Recorded events")).to_contain_text(
        "Wrong handler recorded."
    )
    assert not page.console_errors


def test_form_that_never_offered_a_new_location_rejects_it_and_restores_focus(page, sign_in_as):
    sign_in_as("supervisor")
    case = example(1)
    block = case.parts.get(sequence=1).blocks.get(number=1)
    page.goto(reverse("stations:check", kwargs=target(case, "embedding", block)))
    token = page.locator("#scan-form [name=token]")
    earlier = token.input_value()
    before = Scan.objects.count(), CustodyEvent.objects.count()
    new = location(User.objects.get(username="demo_supervisor"), "ADDED")
    page.reload()
    pick(field(page, "Verify at location"), label=str(new))
    # Submit the newer selection with the signed page that preceded the addition.
    token.evaluate("(field, old) => field.value = old", earlier)
    identifier = field(page, "Identifier")
    identifier.fill(f"{case.number}-A1")
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text("This form is out of date")
    expect(identifier).to_be_focused()
    expect(identifier).to_have_value("")
    expect(native_select(field(page, "Verify at location"))).to_have_value("")
    assert (Scan.objects.count(), CustodyEvent.objects.count()) == before
    pick(field(page, "Verify at location"), label=str(new))
    identifier.fill(f"{case.number}-A1")
    identifier.press("Enter")
    expect(page.locator("#scan-result")).to_contain_text(f"Verified at {new} by")
    assert not page.console_errors


def test_staining_help_distinguishes_single_and_batch_checks(page, sign_in_as):
    sign_in_as("supervisor")
    page.goto(reverse("histology:staining-case", args=[example(1).pk]))
    open_help(page)
    assert help_id(page) == "histology-staining-case"
    steps = page.locator("#vr-documentation #vr-help-tasks")
    expect(steps).to_contain_text("records you as the last handler and keeps the current location")
    expect(steps).to_contain_text("Record checked. This leaves custody unchanged.")
