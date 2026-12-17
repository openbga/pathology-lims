"""Round-four checks for the catalog and retained entries in the rendered bench forms."""

import re
from html import unescape

import pytest

from histology.models import Slide
from histology.services import withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, main_text, reject

blocks = bench.blocks
slide = bench.slide
pytestmark = pytest.mark.django_db


def selected_or_named(page, stain):
    html = page.content.decode()
    value = rendered_inputs(html).get("stain", "")
    if value.split(".")[0] == str(stain.pk):
        return True
    main = html.split("<main", 1)[1].split("</main>", 1)[0]
    outside_options = re.sub(r"<select\b.*?</select>", "", main, flags=re.S)
    return stain.name in unescape(re.sub(r"<[^>]+>", " ", outside_options))


@pytest.mark.parametrize("route", ["cut", "cut-case"])
@pytest.mark.parametrize("valid", [True, False])
def test_retiring_both_the_step_and_the_catalog_choice_preserves_the_operators_selection(
    client, supervisor, histotechnologist, case, blocks, he, pas, route, valid
):
    client.force_login(histotechnologist)
    address = url(route, case.pk, *([blocks[0].pk] if route == "cut" else []))
    entries = rendered_inputs(client.get(address).content.decode())
    entries.update(kind="deeper", stain=f"{pas.pk}.1")
    entries["count" if route == "cut" else "cut-0-count"] = "3" if valid else ""
    retire(supervisor, pas)
    for block in blocks:
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Empty synthetic cassette.",
        )
    page = client.post(address, entries)
    assert page.status_code == 200 and not button(page, "Record slides")
    assert not Slide.objects.exists() and rendered_inputs(page.content.decode())["kind"] == "deeper"
    assert selected_or_named(page, pas), "The retired form lost the operator's selected PAS."


@pytest.mark.parametrize("route", ["cut", "prepare", "cut-again", "cut-case"])
def test_unavailable_stain_reference_is_identified_on_the_field(
    client, supervisor, histotechnologist, case, parts, blocks, slide, he, pas, route
):
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    target = {
        "cut": [blocks[1].pk],
        "prepare": [parts[0].pk],
        "cut-again": [slide.pk],
        "cut-case": [],
    }[route]
    client.force_login(histotechnologist)
    address = url(route, case.pk, *target)
    inputs = rendered_inputs(client.get(address).content.decode())
    # An incomplete or previously stored entry can name a syntactically valid,
    # unoffered option. No colleague changes anything between GET and POST.
    inputs["stain"] = f"{max(he.pk, pas.pk) + 1}.1"
    before = Slide.objects.count()
    page = client.post(address, inputs)
    assert page.status_code == 200 and before == Slide.objects.count()
    assert page.context["form"]["stain"].errors, main_text(page)


def test_recut_opened_after_the_original_stain_is_retired_explains_the_substitution(
    client,
    histotechnologist,
    supervisor,
    case,
    blocks,
    he,
    pas,
):
    from histology.tests.test_staining_review_round3_redraw import cut

    original = cut(histotechnologist, case, blocks[0], 1, pas)
    reject(supervisor, case, original, replace=True)
    retire(supervisor, pas)
    client.force_login(histotechnologist)
    address = url("cut-again", case.pk, original.pk)
    page = client.get(address)
    assert page.status_code == 200 and button(page, "Record the slide")
    data = rendered_inputs(page.content.decode())
    assert not any(
        str(value).startswith(f"{pas.pk}.")
        for value, label in page.context["form"].fields["stain"].choices
    )
    if not data["stain"]:
        return
    message = main_text(page).lower()
    if any(
        word in message for word in ("no longer offered", "retired", "unavailable", "substitut")
    ):
        return
    sent = client.post(address, data)
    replacement = Slide.objects.filter(replaces=original).first()
    assert replacement is None or replacement.stain_revision.stain_id == pas.pk, (
        "The page says the rejected slide's stain is offered. A normal submit selected a "
        "different stain without telling the operator the original was unavailable.",
        sent.status_code,
        data["stain"],
        replacement.stain_revision.stain_id if replacement else None,
    )
