"""Round-three review of real stain choices, locked refusals, and retired forms."""

import re
from html import unescape

import pytest

from core.models import AuditEvent
from histology import microtomy_views, staining_views
from histology.microtomy import STAIN_NOT_OFFERED
from histology.models import Slide
from histology.services import withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_cutting import rename
from histology.tests.test_staining_review_round3_redraw import button, main_text, reject

blocks = bench.blocks
slide = bench.slide
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("route", ["cut", "prepare", "cut-again", "cut-case"])
@pytest.mark.parametrize("timing", ["before-post", "in-service"])
@pytest.mark.parametrize("revised", [False, True])
def test_redraw_explains_that_the_chosen_stain_is_no_longer_offered(
    client,
    supervisor,
    histotechnologist,
    he,
    pas,
    case,
    slide,
    blocks,
    parts,
    route,
    timing,
    monkeypatch,
    revised,
):
    client.force_login(histotechnologist)
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    target = {
        "cut": [blocks[1].pk],
        "cut-case": [],
        "prepare": [parts[1].pk],
        "cut-again": [slide.pk],
    }[route]
    address = url(route, case.pk, *target)
    original = client.get(address)
    data = rendered_inputs(original.content.decode())
    assert f'value="{pas.pk}.1"' in original.content.decode()
    data["stain"] = f"{pas.pk}.1"

    def change_catalog():
        if revised:
            rename(supervisor, pas, "Revised special stain")
        retire(supervisor, pas)

    if timing == "before-post":
        change_catalog()
    else:
        mod = staining_views if route == "cut-again" else microtomy_views
        opname = {
            "cut": "cut_slides",
            "cut-case": "cut_slides",
            "cut-again": "cut_again",
            "prepare": "prepare_from_part",
        }[route]
        service = getattr(mod, opname)

        def during(**kwargs):
            commit_elsewhere(change_catalog)
            return service(**kwargs)

        monkeypatch.setattr(mod, opname, during)
    before = Slide.objects.count()
    page = client.post(address, data)
    assert page.status_code == 200 and Slide.objects.count() == before
    choices = page.context["form"].fields["stain"].choices
    assert all(not str(value).startswith(f"{pas.pk}.") for value, _ in choices)
    error = " ".join(page.context["form"]["stain"].errors)
    assert STAIN_NOT_OFFERED in error or any(
        word in error.lower() for word in ("retired", "no longer", "inactive", "active stain")
    ), error


@pytest.mark.parametrize("route", ["cut", "cut-case", "prepare", "cut-again"])
def test_stain_reactivated_after_a_refusal_is_described_as_one_of_the_current_choices(
    client,
    supervisor,
    histotechnologist,
    case,
    parts,
    blocks,
    slide,
    he,
    pas,
    route,
    monkeypatch,
):
    from catalog.services import update_stain
    from histology.tests.test_staining_review_round3_redraw import after_refusal

    target = {
        "cut": [blocks[1].pk],
        "cut-case": [],
        "prepare": [parts[1].pk],
        "cut-again": [slide.pk],
    }[route]
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    client.force_login(histotechnologist)
    address = url(route, case.pk, *target)
    data = rendered_inputs(client.get(address).content.decode())
    data["stain"] = f"{pas.pk}.1"
    retire(supervisor, pas)

    def restore():
        pas.refresh_from_db()
        update_stain(
            actor=supervisor,
            stain_id=pas.pk,
            expected_revision=pas.revision,
            reason="Approved synthetic stain again.",
            is_active=True,
        )

    views = staining_views if route == "cut-again" else microtomy_views
    op = {
        "cut": "cut_slides",
        "cut-case": "cut_slides",
        "prepare": "prepare_from_part",
        "cut-again": "cut_again",
    }[route]
    after_refusal(monkeypatch, views, op, restore)
    page = client.post(address, data)
    assert page.status_code == 200
    actual = rendered_inputs(page.content.decode())
    assert actual["stain"] == data["stain"]
    assert client.post(address, actual).status_code == 302
    assert STAIN_NOT_OFFERED not in page.context["form"]["stain"].errors


@pytest.mark.parametrize("route", ["cut", "cut-case", "prepare"])
def test_a_count_error_does_not_hide_that_the_chosen_stain_was_retired(
    client,
    histotechnologist,
    supervisor,
    case,
    parts,
    blocks,
    he,
    pas,
    route,
):
    target = {"cut": [blocks[0].pk], "cut-case": [], "prepare": [parts[0].pk]}[route]
    client.force_login(histotechnologist)
    address = url(route, case.pk, *target)
    data = rendered_inputs(client.get(address).content.decode())
    data["stain"] = f"{pas.pk}.1"
    data["cut-0-count" if route == "cut-case" else "count"] = ""
    retire(supervisor, pas)
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.exists()
    assert rendered_inputs(page.content.decode())["stain"] == ""
    assert page.context["form"]["stain"].errors, (
        "The typed stain disappeared when retired, without a stain field error."
    )


@pytest.mark.parametrize("count", ["3", ""])
def test_retired_block_keeps_the_chosen_stain_when_its_catalog_label_changes(
    client,
    supervisor,
    histotechnologist,
    he,
    pas,
    case,
    blocks,
    count,
):
    block = blocks[0]
    client.force_login(histotechnologist)
    address = url("cut", case.pk, block.pk)
    data = rendered_inputs(client.get(address).content.decode())
    data.update(stain=f"{pas.pk}.1", kind="level", count=count)
    rename(supervisor, pas, "Revised special stain")
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=block.pk,
        expected_revision=block.revision,
        reason="Empty synthetic cassette.",
    )
    page = client.post(address, data)
    assert page.status_code == 200 and not button(page, "Record slides")
    assert "withdrawn by" in main_text(page)
    actual = rendered_inputs(page.content.decode())
    assert actual["kind"] == "level" and actual["count"] == count
    assert not Slide.objects.filter(block=block).exists()
    # A retired page can also keep the choice as read-only text outside the options list.
    body = page.content.decode().split("<main", 1)[1].split("</main>", 1)[0]
    outside_choices = re.sub(r"<select\b.*?</select>", "", body, flags=re.S)
    visible = unescape(re.sub(r"<[^>]+>", " ", outside_choices))
    assert (
        actual.get("stain", "").split(".")[0] == str(pas.pk)
        or "Periodic acid-Schiff" in visible
        or "Revised special stain" in visible
    ), actual.get("stain")


@pytest.mark.parametrize("reason", ["Synthetic reason.", ""])
def test_retired_reject_only_carries_the_revision_it_displays(
    client,
    histotechnologist,
    supervisor,
    case,
    slide,
    reason,
):
    client.force_login(histotechnologist)
    address = url("reject", case.pk, slide.pk)
    original = rendered_inputs(client.get(address).content.decode())
    original.update(reason=reason, to_cut_again="yes")
    reject(supervisor, case, slide)
    before = AuditEvent.objects.count()
    page = client.post(address, original)
    assert page.context["target"].rejected and not button(page, "Reject slide")
    slide.refresh_from_db()
    assert page.context["target"].revision == slide.revision
    data = rendered_inputs(page.content.decode())
    assert page.context["form"]["to_cut_again"].value() == "yes"
    assert page.context["form"]["reason"].value() == reason
    assert AuditEvent.objects.count() == before
    assert data.get("expected_revision", "") in ("", str(slide.revision)), (
        data.get("expected_revision"),
        slide.revision,
    )
