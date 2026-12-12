"""Cut slides from a demonstration block with the default stain, and make a touch preparation from
its part, at the microtomy bench."""

import re

import pytest
from django.urls import reverse
from helpers import field, native_select, pick, sign_in
from playwright.sync_api import expect
from test_phone_layout import check

pytestmark = pytest.mark.django_db(transaction=True)


def test_cut_slides_and_make_a_preparation(page, demo, view):
    from cases.models import Case

    case = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-001")
    problems = []
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto("/histology/microtomy/")
    expect(page.get_by_role("heading", level=1, name="Microtomy")).to_be_visible()
    # The seed cut A1; B1 and B2 wait in the queue.
    expect(page.get_by_role("link", name=f"{case.number}-A1", exact=True)).to_have_count(0)
    if view.phone:
        check(page, "Microtomy queue", problems)
    page.get_by_role("link", name=f"{case.number}-B1", exact=True).click()
    expect(page.get_by_role("heading", level=1, name=f"Slides · {case.number}")).to_be_visible()
    expect(
        page.get_by_text(re.compile(r"A1-1 · Initial · Hematoxylin and eosin \(HE\)"))
    ).to_be_visible()
    if view.phone:
        check(page, "Slides page", problems)

    page.get_by_role("link", name="Cut slides from block B1").click()
    expect(field(page, "Stain")).to_be_visible()
    field(page, "Slides").fill("2")
    pick(field(page, "Kind"), label="Level")
    if view.phone:
        check(page, "Cut slides", problems)
    page.get_by_role("button", name="Record slides", exact=True).click()
    expect(page.get_by_text("Slides cut from block B1: B1-1, B1-2.")).to_be_visible()
    expect(
        page.get_by_text(re.compile(r"B1-2 · Level · Hematoxylin and eosin \(HE\)"))
    ).to_be_visible()

    page.get_by_role("link", name="Make preparations from part B").click()
    pick(field(page, "Kind"), label="Touch preparation")
    page.get_by_role("button", name="Record preparations", exact=True).click()
    expect(page.get_by_text("Preparations of part B: B-1.")).to_be_visible()

    page.get_by_role("link", name="Cut first slides").click()
    expect(field(page, "Block B2")).to_have_value("1")
    page.get_by_role("button", name="Record slides", exact=True).click()
    expect(page.get_by_text(re.compile(r"1 slide cut for "))).to_be_visible()
    assert not problems, problems
    page.goto("/histology/microtomy/")
    expect(page.get_by_role("link", name=re.compile(re.escape(case.number)))).to_have_count(0)


def test_marker_only_edit_names_the_revised_catalog_selection_at_the_bench(page, demo, view):
    from accounts.models import User
    from cases.models import Case
    from catalog.services import create_stain, update_stain
    from histology.models import Block, Slide

    supervisor = User.objects.get(username="demo_supervisor")
    stain = create_stain(actor=supervisor, name="Synthetic marker", code="E2E-REV", kind="ihc")
    case = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-001")
    block = Block.objects.get(part__case=case, part__sequence=2, number=1)
    sign_in(page, "demo_histotechnologist", demo.password)
    page.goto(reverse("histology:cut", args=[case.pk, block.pk]))
    pick(field(page, "Stain"), label="Synthetic marker (E2E-REV), revision 1")
    field(page, "Slides").fill("2")

    update_stain(
        actor=supervisor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="Synthetic setup updated",
        clone="Example revised clone",
    )
    page.get_by_role("button", name="Record slides", exact=True).press("Enter")
    expect(
        page.get_by_text(re.compile(r"open Stains and review Revision 2 for E2E-REV"))
    ).to_be_visible()
    expect(native_select(field(page, "Stain"))).to_have_value(f"{stain.pk}.2")
    expect(field(page, "Slides")).to_have_value("2")
    assert not Slide.objects.filter(block=block).exists()
    problems = []
    if view.phone:
        check(page, "Revised marker selection", problems)
    assert not problems, problems

    catalog = page.context.new_page()
    try:
        catalog.goto(reverse("catalog:stain-list"))
        catalog.get_by_role("link", name="Synthetic marker", exact=True).press("Enter")
        catalog.get_by_role("link", name="Revision 2", exact=True).press("Enter")
        expect(catalog.get_by_text("Example revised clone", exact=True)).to_be_visible()
    finally:
        catalog.close()

    page.get_by_role("button", name="Record slides", exact=True).press("Enter")
    expect(page.get_by_text("Slides cut from block B1: B1-1, B1-2.")).to_be_visible()
    assert list(
        Slide.objects.filter(block=block)
        .order_by("number")
        .values_list("stain_revision__sequence", flat=True)
    ) == [2, 2]
