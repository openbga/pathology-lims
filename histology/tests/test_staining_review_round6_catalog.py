"""Adjacent states for choosing, retiring and restoring stains on the bench forms."""

import pytest

from catalog.models import Stain
from catalog.services import update_stain
from core.models import AuditEvent
from histology.microtomy import prepare_from_part
from histology.models import Slide
from histology.services import withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_cutting import rename
from histology.tests.test_staining_review_round3_redraw import button, cut, main_text, reject

blocks = bench.blocks
pytestmark = pytest.mark.django_db


def restore(supervisor, stain):
    stain.refresh_from_db()
    update_stain(
        actor=supervisor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="Resume the example stain.",
        is_active=True,
    )


@pytest.mark.parametrize("timing", ["before-opening", "after-opening"])
def test_recut_cannot_ask_for_a_stain_from_an_empty_catalog(
    client, histotechnologist, supervisor, case, blocks, pas, timing
):
    # A catalog need not have a default. Its one stain has been used on the slide.
    assert list(Stain.objects.values_list("pk", flat=True)) == [pas.pk]
    original = cut(histotechnologist, case, blocks[0], 1, pas)
    reject(supervisor, case, original, replace=True)
    client.force_login(histotechnologist)
    address = url("cut-again", case.pk, original.pk)
    if timing == "after-opening":
        entries = rendered_inputs(client.get(address).content.decode())
        assert entries["stain"] == f"{pas.pk}.1"
    retire(supervisor, pas)
    before = AuditEvent.objects.filter(action="slide.cut_again").count()
    empty = client.get(address) if timing == "before-opening" else client.post(address, entries)
    assert empty.status_code == 200
    assert not Stain.objects.filter(is_active=True).exists()
    # Repeating the offered step from the rendered HTML cannot possibly make the slide.
    redraw = client.post(address, rendered_inputs(empty.content.decode()))
    assert redraw.status_code == 200
    assert not Slide.objects.filter(replaces=original).exists()
    assert AuditEvent.objects.filter(action="slide.cut_again").count() == before
    # An active catalog entry makes the very same business step possible again.
    restore(supervisor, pas)
    fresh = client.get(address)
    assert button(fresh, "Record the slide")
    assert client.post(address, rendered_inputs(fresh.content.decode())).status_code == 302
    assert Slide.objects.get(replaces=original).stain_revision.stain_id == pas.pk
    for page in (empty, redraw):
        assert not button(page, "Record the slide"), (
            "The form offers Record and tells the technician to choose a stain, "
            "but there is no active stain. Only restoring one made the step possible.",
            page.context["form"].fields["stain"].choices,
            main_text(page),
        )


@pytest.mark.parametrize("source", ["block", "part"])
def test_recut_requires_and_records_a_deliberate_alternative(
    client, histotechnologist, supervisor, case, parts, blocks, pas, he, source
):
    if source == "block":
        original = cut(histotechnologist, case, blocks[0], 1, pas)
    else:
        original = prepare_from_part(
            actor=histotechnologist,
            case_id=case.pk,
            part_id=parts[0].pk,
            first=1,
            count=1,
            kind="smear",
            stain=pas.pk,
        )[0]
    reject(supervisor, case, original, replace=True)
    retire(supervisor, pas)
    client.force_login(histotechnologist)
    address = url("cut-again", case.pk, original.pk)
    opened = client.get(address)
    data = rendered_inputs(opened.content.decode())
    assert data["stain"] == "" and "no longer offered" in main_text(opened)
    refused = client.post(address, data)
    assert refused.context["form"]["stain"].errors
    assert not Slide.objects.filter(replaces=original).exists()
    entries = rendered_inputs(refused.content.decode())
    entries["stain"] = f"{he.pk}.1"
    assert client.post(address, entries).status_code == 302
    made = Slide.objects.get(replaces=original)
    assert (made.part_id, made.block_id) == (original.part_id, original.block_id)
    assert made.stain_revision.stain_id == he.pk


@pytest.mark.parametrize("route", ["cut", "cut-case"])
def test_retired_form_names_current_label_and_handles_catalog_restoration(
    client, supervisor, histotechnologist, case, blocks, pas, route
):
    client.force_login(histotechnologist)
    address = url(route, case.pk, *([blocks[0].pk] if route == "cut" else []))
    data = rendered_inputs(client.get(address).content.decode())
    data.update(kind="deeper", stain=f"{pas.pk}.1")
    rename(supervisor, pas, "Example revised special stain")
    retire(supervisor, pas)
    for block in blocks:
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Synthetic cassette withdrawn.",
        )
    retired = client.post(address, data)
    assert retired.status_code == 200 and not button(retired, "Record slides")
    assert "Example revised special stain (PAS)" in main_text(retired)
    assert "no longer offered" in main_text(retired)
    restore(supervisor, pas)
    restored = client.post(address, data)
    assert restored.status_code == 200 and not button(restored, "Record slides")
    assert rendered_inputs(restored.content.decode())["stain"] == f"{pas.pk}.2"
    assert "no longer offered" not in main_text(restored)
    assert not Slide.objects.exists()


@pytest.mark.parametrize("route", ["cut", "prepare", "cut-again", "cut-case"])
def test_a_never_issued_stain_revision_is_not_described_as_a_catalog_change(
    client, supervisor, histotechnologist, case, parts, blocks, pas, route
):
    target = {"cut": [blocks[0].pk], "prepare": [parts[0].pk], "cut-case": []}
    if route == "cut-again":
        original = cut(histotechnologist, case, blocks[0], 1, pas)
        reject(supervisor, case, original, replace=True)
        target[route] = [original.pk]
    client.force_login(histotechnologist)
    address = url(route, case.pk, *target[route])
    issued = client.get(address)
    assert list(pas.revisions.values_list("sequence", flat=True)) == [1]
    entries = rendered_inputs(issued.content.decode())
    assert f'value="{pas.pk}.1"' in issued.content.decode()
    # The entity exists, but this exact option has never existed. No catalog edit takes place.
    entries["stain"] = f"{pas.pk}.2"
    slides = Slide.objects.count()
    page = client.post(address, entries)
    assert page.status_code == 200 and Slide.objects.count() == slides
    assert list(pas.revisions.values_list("sequence", flat=True)) == [1]
    errors = " ".join(page.context["form"]["stain"].errors)
    assert errors and "changed in the catalog" not in errors.lower(), errors


@pytest.mark.parametrize("reason", ["Synthetic inclusion.", ""])
def test_reject_classifies_an_impossible_positive_revision_as_an_incomplete_claim(
    client, supervisor, histotechnologist, case, blocks, pas, reason
):
    original = cut(histotechnologist, case, blocks[0], 1, pas)
    client.force_login(supervisor)
    address = url("reject", case.pk, original.pk)
    entry = rendered_inputs(client.get(address).content.decode())
    real = entry["expected_revision"]
    entry.update(expected_revision=str(2**31), reason=reason, to_cut_again="no")
    before = AuditEvent.objects.filter(action="slide.rejected").count()
    page = client.post(address, entry)
    original.refresh_from_db()
    assert page.status_code == 200 and original.rejected_at is None
    assert AuditEvent.objects.filter(action="slide.rejected").count() == before
    assert rendered_inputs(page.content.decode())["expected_revision"] == real
    assert str(original.revision) == real
    errors = " ".join(page.context["form"].non_field_errors())
    assert "out of date" in errors.lower() or "incomplete" in errors.lower(), errors
