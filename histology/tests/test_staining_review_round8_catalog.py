"""Which explanation and action survive simultaneous catalog and recut changes."""

import pytest

from catalog.models import Stain
from catalog.services import create_stain
from core.models import AuditEvent
from histology.microtomy import cut_again
from histology.models import Slide
from histology.services import withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_cutting import rename
from histology.tests.test_staining_review_round3_redraw import button, cut, main_text, reject
from histology.tests.test_staining_review_round6_catalog import restore
from histology.tests.test_staining_review_round7_catalog import during_recut_validation

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "change",
    [
        "restored",
        "number-moved",
        "stain-revised",
        "different-stain",
        "replacement-completed",
        "missing-first",
        "missing-stain",
        "unissued-stain",
    ],
)
def test_skipped_recut_uses_the_specific_reason_on_the_new_reading(
    client, histotechnologist, supervisor, case, blocks, pas, monkeypatch, change
):
    original = cut(histotechnologist, case, blocks[0], 1, pas)
    reject(supervisor, case, original, replace=True)
    address = url("cut-again", case.pk, original.pk)
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(address).content.decode())
    assert data["stain"] == f"{pas.pk}.1" and data["first"] == "2"
    if change == "missing-first":
        data["first"] = ""
    elif change == "missing-stain":
        data["stain"] = ""
    elif change == "unissued-stain":
        data["stain"] = f"{pas.pk}.2"
    retire(supervisor, pas)
    assert not Stain.objects.filter(is_active=True).exists()

    def colleague():
        if change == "different-stain":
            create_stain(actor=supervisor, code="ALT", name="Example alternative", kind="special")
            return
        restore(supervisor, pas)
        if change == "number-moved":
            cut(supervisor, case, blocks[0], 2, pas)
        elif change == "stain-revised":
            rename(supervisor, pas, "Revised example PAS")
        elif change == "replacement-completed":
            cut_again(
                actor=supervisor, case_id=case.pk, slide_id=original.pk, first=2, stain=pas.pk
            )

    initial_events = AuditEvent.objects.filter(action="slide.cut_again").count()
    with monkeypatch.context() as patch:
        committed = during_recut_validation(patch, colleague)
        result = client.post(address, data)
    assert committed and result.status_code == 200
    page_text = main_text(result)
    outputs = rendered_inputs(result.content.decode())
    if change == "replacement-completed":
        assert not button(result, "Record the slide")
        assert "already, as A1-2" in page_text
        assert "first" not in outputs and "stain" not in outputs
        assert Slide.objects.get(replaces=original).cut_by_id == supervisor.pk
        assert AuditEvent.objects.filter(action="slide.cut_again").count() == initial_events + 1
        return
    assert not Slide.objects.filter(replaces=original).exists()
    assert AuditEvent.objects.filter(action="slide.cut_again").count() == initial_events
    assert button(result, "Record the slide") and "offers no stain" not in page_text
    general = " ".join(result.context["form"].non_field_errors())
    stain_errors = " ".join(result.context["form"]["stain"].errors)
    if change == "restored":
        assert "changed while you were saving" in general
    else:
        assert "changed while you were saving" not in general
    if change == "number-moved":
        assert "A1-3" in general and outputs["first"] == "3"
    elif change == "stain-revised":
        assert "Revised example PAS" in stain_errors and outputs["stain"] == f"{pas.pk}.2"
    elif change == "different-stain":
        assert "no longer offered" in stain_errors and outputs["stain"] == ""
        alternative = Stain.objects.get(code="ALT")
        outputs["stain"] = f"{alternative.pk}.1"
    elif change == "missing-first":
        assert "incomplete" in general.lower() and outputs["first"] == "2"
    elif change in ("missing-stain", "unissued-stain"):
        assert "choose" in stain_errors.lower() and outputs["stain"] == ""
        outputs["stain"] = f"{pas.pk}.1"
    assert client.post(address, outputs).status_code == 302
    made = Slide.objects.get(replaces=original)
    assert made.number == int(outputs["first"])
    assert f"{made.stain_revision.stain_id}.{made.stain_revision.sequence}" == outputs["stain"]
    assert AuditEvent.objects.filter(action="slide.cut_again").count() == initial_events + 1


@pytest.mark.parametrize("route", ["cut-case", "prepare", "cut-again"])
def test_genuine_retired_history_and_unissued_stain_options_on_actionable_forms(
    client, histotechnologist, supervisor, case, blocks, parts, he, pas, route
):
    if route == "cut-again":
        original = cut(histotechnologist, case, blocks[0], 1, he)
        reject(supervisor, case, original, replace=True)
    targets = {"cut-case": [], "prepare": [parts[0].pk]}
    if route == "cut-again":
        targets[route] = [original.pk]
    client.force_login(histotechnologist)
    address = url(route, case.pk, *targets[route])
    opened = client.get(address)
    data = rendered_inputs(opened.content.decode())
    assert f'value="{pas.pk}.1"' in opened.content.decode()
    rename(supervisor, pas, "Revised example PAS")
    retire(supervisor, pas)
    assert set(pas.revisions.values_list("sequence", flat=True)) == {1, 2}
    number_before = Slide.objects.count()
    for seq in (1, 2, 3):
        refused = client.post(address, {**data, "stain": f"{pas.pk}.{seq}"})
        assert refused.status_code == 200 and Slide.objects.count() == number_before
        errors = " ".join(refused.context["form"]["stain"].errors)
        assert rendered_inputs(refused.content.decode())["stain"] == ""
        if seq <= 2:
            assert "Revised example PAS" in errors and "no longer offered" in errors
        else:
            assert "choose" in errors.lower() and "no longer offered" not in errors
            assert "changed in the catalog" not in errors
    restore(supervisor, pas)
    refreshed = client.post(address, {**data, "stain": f"{pas.pk}.1"})
    choice = rendered_inputs(refreshed.content.decode())
    assert "Revised example PAS" in " ".join(refreshed.context["form"]["stain"].errors)
    assert choice["stain"] == f"{pas.pk}.2"
    assert client.post(address, choice).status_code == 302
    new_slides = Slide.objects.filter(stain_revision__stain=pas)
    assert new_slides.exists() and not new_slides.exclude(stain_revision__sequence=2).exists()


def test_whole_case_retirement_preserves_only_a_stain_revision_that_existed(
    client, histotechnologist, supervisor, case, blocks, he, pas
):
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    rename(supervisor, pas, "Revised example PAS")
    retire(supervisor, pas)
    for block in blocks:
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Synthetic cassette withdrawn.",
        )
    for seq in (1, 2, 3):
        page = client.post(address, {**data, "stain": f"{pas.pk}.{seq}"})
        assert page.status_code == 200 and not button(page, "Record slides")
        assert not page.context["form"]["stain"].errors
        notes = " ".join(page.context["form"].non_field_errors())
        assert ("Your stain choice" in notes) == (seq <= 2)
        assert "no block" in notes.lower() and "choose a stain" not in notes.lower()
        assert not Slide.objects.exists()
