"""An ordered slide can be rejected and replaced from the existing bench pages."""

import re

import pytest
from django.urls import reverse
from helpers import contrast_failures, field, sign_in, theme_samples
from playwright.sync_api import expect
from test_documentation import help_id, open_help
from test_panel_spacing import CHECK
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def test_ordered_replacement_and_check(page, demo, view):
    from accounts.models import User
    from cases.seed import demo_cases
    from further_work import selectors, services
    from histology.models import Slide

    case = demo_cases(["DEMO-REQ-003"])["DEMO-REQ-003"]
    pathologist = User.objects.get(username="demo_pathologist")
    bench = User.objects.get(username="demo_histotechnologist")
    choices = selectors.options(pathologist, case.pk)
    source = next(item for item in choices.sources if item.slide_id is None)
    revision = next(
        row
        for row in choices.revisions
        if row.stain.kind == "routine" and not row.stain.needs_control
    )
    order = services.place(
        actor=pathologist,
        case_id=case.pk,
        token=choices.token,
        kind="level",
        source=source.key,
        revision_id=revision.pk,
        reason="Demonstration request.",
    )
    opened = selectors.detail(bench, case.pk, order.pk)
    output = services.produce(
        actor=bench, case_id=case.pk, order_id=order.pk, token=opened.tokens["produce"]
    )
    code = opened.next_output.removeprefix(f"{case.number}-")
    problems = []

    def verify(where):
        if view.phone:
            check(page, where, problems)
        else:
            problems.extend(page.evaluate(CHECK)["problems"])
        assert not contrast_failures(theme_samples(page))
        open_help(page)
        assert help_id(page) == f"histology-{where}"
        page.get_by_role("button", name="Close documentation", exact=True).click()

    sign_in(page, bench.username, demo.password)
    page.goto(f"/histology/cases/{case.pk}/staining/")
    expect(page.get_by_text("The case has open orders.", exact=False)).to_be_visible()
    verify("staining-case")
    link = page.get_by_role("link", name=opened.number, exact=True)
    expect(link).to_have_attribute("href", reverse("further_work:detail", args=[case.pk, order.pk]))
    link.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_contain_text(opened.number)
    page.goto(f"/histology/cases/{case.pk}/staining/")
    page.get_by_role("link", name=f"Reject slide {code}", exact=True).press("Enter")
    expect(
        page.get_by_text("Rejecting this slide leaves its order open", exact=False)
    ).to_be_visible()
    verify("reject")
    field(page, "Reason for rejecting").fill("Demonstration replacement.")
    page.get_by_role("button", name="Reject slide", exact=True).press("Enter")
    page.get_by_role("link", name=f"Cut again slide {code}", exact=True).press("Enter")
    expect(page.get_by_text("The further work order keeps", exact=False)).to_be_visible()
    expect(page.locator('[name="stain"]')).to_have_count(0)
    verify("cut-again")
    page.get_by_role("button", name="Record the slide", exact=True).press("Enter")
    expect(page.get_by_text(f"Slide {code} cut again as", exact=False)).to_be_visible()
    replacement = Slide.objects.get(replaces_id=output.slide_id)
    assert replacement.stain_revision_id == revision.pk
    current = selectors.detail(bench, case.pk, order.pk)
    assert current.slide_id == replacement.pk
    new_code = current.output.removeprefix(f"{case.number}-")
    waiting = page.get_by_role("region", name=re.compile("^To stain"))
    waiting.get_by_role("checkbox", name=f"Select slide {new_code}", exact=True).check()
    waiting.get_by_role("button", name="Record stained").click()
    expect(link).to_be_visible()
    if view.phone:
        check(page, "to-check", problems)
    field(page, "Slide identifier").fill(current.output)
    field(page, "Slide identifier").press("Enter")
    expect(page.get_by_text("Every expected slide of this case is checked.")).to_be_visible()
    expect(field(page, "Slide identifier")).to_be_focused()
    expect(link).to_have_count(0)
    assert selectors.detail(bench, case.pk, order.pk).status == "Completed"
    assert not problems, problems
