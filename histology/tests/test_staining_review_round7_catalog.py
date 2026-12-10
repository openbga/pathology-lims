"""Round-six checks for empty replacement-stain lists and real catalog and slide revisions."""

import pytest

from catalog.models import Stain
from core.models import AuditEvent
from histology import staining_views
from histology.checking import record_stained
from histology.forms import RecutForm, RejectForm
from histology.microtomy import Cut, cut_again, cut_slides
from histology.models import Slide
from histology.services import withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs, retire
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_cutting import rename
from histology.tests.test_staining_review_round3_redraw import (
    after_refusal,
    button,
    cut,
    main_text,
    reject,
)
from histology.tests.test_staining_review_round6_catalog import restore

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


def during_recut_validation(monkeypatch, change):
    original = RecutForm.is_valid
    changed = []

    def validate(form):
        result = original(form)
        if not changed:
            commit_elsewhere(change)
            changed.append(True)
        return result

    monkeypatch.setattr(RecutForm, "is_valid", validate)
    return changed


def test_reactivating_the_only_stain_during_save_cannot_give_an_unexplained_unsaved_recut(
    client, histotechnologist, supervisor, case, blocks, pas, monkeypatch
):
    original = cut(histotechnologist, case, blocks[0], 1, pas)
    reject(supervisor, case, original, replace=True)
    address = url("cut-again", case.pk, original.pk)
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(address).content.decode())
    assert data["stain"] == f"{pas.pk}.1"
    retire(supervisor, pas)
    assert not Stain.objects.filter(is_active=True).exists()
    before = AuditEvent.objects.filter(action="slide.cut_again").count()
    with monkeypatch.context() as patch:
        changed = during_recut_validation(patch, lambda: restore(supervisor, pas))
        page = client.post(address, data)
    assert changed and list(pas.revisions.values_list("sequence", flat=True)) == [1]
    if page.status_code == 302:
        assert Slide.objects.get(replaces=original).stain_revision.stain_id == pas.pk
        assert AuditEvent.objects.filter(action="slide.cut_again").count() == before + 1
        return
    assert page.status_code == 200 and not Slide.objects.filter(replaces=original).exists()
    assert AuditEvent.objects.filter(action="slide.cut_again").count() == before
    assert button(page, "Record the slide")
    entries = rendered_inputs(page.content.decode())
    assert (entries["stain"], entries["first"]) == (data["stain"], data["first"])
    errors = list(page.context["form"].non_field_errors()) + list(
        page.context["form"]["stain"].errors
    )
    assert client.post(address, entries).status_code == 302
    assert Slide.objects.get(replaces=original).stain_revision.stain_id == pas.pk
    alerts = [str(message) for message in page.context["messages"]]
    assert errors or alerts, (
        "The POST saved nothing and returned the same actionable form without a notice."
    )


@pytest.mark.parametrize("entry", ["still-active", "step-retired"])
def test_a_never_issued_revision_of_a_retired_stain_is_not_named_as_a_real_form_choice(
    client, histotechnologist, supervisor, case, blocks, he, pas, entry
):
    # HE stays available. PAS revision 1 existed; revision 2 has never existed.
    retire(supervisor, pas)
    assert list(pas.revisions.values_list("sequence", flat=True)) == [1]
    address = url("cut", case.pk, blocks[0].pk)
    client.force_login(histotechnologist)
    opened = client.get(address)
    data = rendered_inputs(opened.content.decode())
    assert f'value="{pas.pk}.1"' not in opened.content.decode()
    if entry == "step-retired":
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=blocks[0].pk,
            expected_revision=blocks[0].revision,
            reason="Synthetic cassette withdrawn.",
        )
    valid_history = client.post(address, {**data, "stain": f"{pas.pk}.1"})
    missing_history = client.post(address, {**data, "stain": f"{pas.pk}.2"})
    assert valid_history.status_code == missing_history.status_code == 200
    assert not Slide.objects.filter(block=blocks[0]).exists()
    assert "no longer offered" in main_text(valid_history)
    if entry == "step-retired":
        assert not button(missing_history, "Record slides")
        assert "Your stain choice" not in main_text(missing_history), (
            "A nonexistent revision was named as a former choice on the retired form.",
            missing_history.context["form"].non_field_errors(),
        )
    else:
        assert button(missing_history, "Record slides")
        errors = list(missing_history.context["form"]["stain"].errors)
        prior = list(valid_history.context["form"]["stain"].errors)
        assert errors and errors != prior, (
            "The redraw gave the never-issued option the same account as the genuine "
            "historical option. It should identify the invalid choice.",
            errors,
        )


@pytest.mark.parametrize("entry", ["old", "future"])
def test_active_catalog_distinguishes_genuine_history_from_an_unissued_option(
    client, histotechnologist, supervisor, case, blocks, pas, entry
):
    address = url("cut", case.pk, blocks[0].pk)
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(address).content.decode())
    data["stain"] = f"{pas.pk}.1" if entry == "old" else f"{pas.pk}.3"
    rename(supervisor, pas, "Example PAS revised")
    assert set(pas.revisions.values_list("sequence", flat=True)) == {1, 2}
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.filter(block=blocks[0]).exists()
    errors = " ".join(page.context["form"]["stain"].errors)
    inputs = rendered_inputs(page.content.decode())
    if entry == "old":
        assert "changed" in errors.lower() and "Example PAS revised" in errors
        assert inputs["stain"] == f"{pas.pk}.2"
    else:
        assert "choose" in errors.lower() and "changed in the catalog" not in errors.lower()
        assert inputs["stain"] == ""
        inputs["stain"] = f"{pas.pk}.2"
    assert client.post(address, inputs).status_code == 302
    assert Slide.objects.get(block=blocks[0]).stain_revision.sequence == 2


def test_unstained_replacement_stays_possible_with_an_empty_catalog(
    client, histotechnologist, supervisor, case, blocks
):
    assert not Stain.objects.filter(is_active=True).exists()
    original = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 1)],
        kind="unstained",
    )[0]
    reject(supervisor, case, original, replace=True)
    address = url("cut-again", case.pk, original.pk)
    client.force_login(histotechnologist)
    opened = client.get(address)
    inputs = rendered_inputs(opened.content.decode())
    assert button(opened, "Record the slide") and "stain" not in inputs
    assert client.post(address, inputs).status_code == 302
    made = Slide.objects.get(replaces=original)
    assert made.kind == "unstained" and made.stain_revision_id is None


def test_recut_completed_during_validation_takes_precedence_over_a_newly_empty_catalog(
    client, histotechnologist, supervisor, case, blocks, pas, monkeypatch
):
    original = cut(histotechnologist, case, blocks[0], 1, pas)
    reject(supervisor, case, original, replace=True)
    client.force_login(histotechnologist)
    address = url("cut-again", case.pk, original.pk)
    entries = rendered_inputs(client.get(address).content.decode())

    def colleague():
        cut_again(actor=supervisor, case_id=case.pk, slide_id=original.pk, first=2, stain=pas.pk)
        retire(supervisor, pas)

    with monkeypatch.context() as patch:
        changed = during_recut_validation(patch, colleague)
        page = client.post(address, {**entries, "first": ""})
    assert changed and page.status_code == 200
    assert not button(page, "Record the slide")
    assert "was cut again already, as A1-2" in main_text(page)
    assert "offers no stain" not in main_text(page)
    assert Slide.objects.filter(replaces=original).count() == 1


def test_out_of_range_revision_recovers_after_an_actual_slide_change(
    client, histotechnologist, supervisor, case, blocks, pas
):
    original = cut(histotechnologist, case, blocks[0], 1, pas)
    client.force_login(histotechnologist)
    address = url("reject", case.pk, original.pk)
    inputs = rendered_inputs(client.get(address).content.decode())
    record_stained(actor=supervisor, case_id=case.pk, slides=[original.pk])
    original.refresh_from_db()
    assert int(inputs["expected_revision"]) < original.revision
    assert RejectForm.base_fields["expected_revision"].clean(str(2**31 - 1)) == 2**31 - 1
    refused = client.post(
        address,
        {**inputs, "expected_revision": str(2**31), "reason": "Fold.", "to_cut_again": "no"},
    )
    assert refused.status_code == 200 and "incomplete" in main_text(refused).lower()
    assert not original.rejected_at
    fresh = rendered_inputs(refused.content.decode())
    assert fresh["expected_revision"] == str(original.revision)
    assert (
        client.post(address, {**fresh, "reason": "Fold.", "to_cut_again": "no"}).status_code == 302
    )
    original.refresh_from_db()
    assert original.rejected_at and original.rejected_reason == "Fold."


def test_stain_retired_after_a_number_refusal_retires_the_recut_from_the_final_reading(
    client, histotechnologist, supervisor, case, blocks, pas, monkeypatch
):
    original = cut(histotechnologist, case, blocks[0], 1, pas)
    reject(supervisor, case, original, replace=True)
    address = url("cut-again", case.pk, original.pk)
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(address).content.decode())
    assert data["first"] == "2"
    cut(supervisor, case, blocks[0], 2, pas)
    after_refusal(monkeypatch, staining_views, "cut_again", lambda: retire(supervisor, pas))
    page = client.post(address, data)
    assert page.status_code == 200 and not Slide.objects.filter(replaces=original).exists()
    assert not button(page, "Record the slide")
    assert "offers no stain" in main_text(page)
    redrawn = rendered_inputs(page.content.decode())
    assert "first" not in redrawn and "stain" not in redrawn
    restore(supervisor, pas)
    current = rendered_inputs(client.get(address).content.decode())
    assert current["first"] == "3" and current["stain"] == data["stain"]
    assert client.post(address, current).status_code == 302


def test_missing_stain_is_still_a_field_error_when_the_catalog_reopens_during_validation(
    client, histotechnologist, supervisor, case, blocks, pas, monkeypatch
):
    original = cut(histotechnologist, case, blocks[0], 1, pas)
    reject(supervisor, case, original, replace=True)
    address = url("cut-again", case.pk, original.pk)
    client.force_login(histotechnologist)
    entries = rendered_inputs(client.get(address).content.decode())
    retire(supervisor, pas)
    with monkeypatch.context() as patch:
        changed = during_recut_validation(patch, lambda: restore(supervisor, pas))
        page = client.post(address, {**entries, "stain": ""})
    assert changed and page.status_code == 200 and button(page, "Record the slide")
    assert page.context["form"]["stain"].errors
    assert not Slide.objects.filter(replaces=original).exists()
    assert "offers no stain" not in main_text(page)
    assert client.post(address, entries).status_code == 302
