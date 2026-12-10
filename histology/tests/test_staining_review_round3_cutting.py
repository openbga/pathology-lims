"""The block rows, catalog choices and labels shown when the case changes while cutting."""

import pytest

from catalog.services import update_stain
from histology import forms, microtomy_views, staining_views
from histology.microtomy import cut_again
from histology.models import Slide
from histology.services import add_blocks, withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import (
    after_refusal,
    button,
    cut,
    main_text,
    reject,
)

blocks = bench.blocks
slide = bench.slide
pytestmark = pytest.mark.django_db(transaction=True)


def rename(supervisor, stain, name):
    stain.refresh_from_db()
    update_stain(
        actor=supervisor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        name=name,
        reason="Revised example stain.",
    )


@pytest.mark.parametrize("route", ["cut", "prepare", "cut-again", "cut-case"])
def test_only_the_displayed_catalog_revision_is_described_as_current(
    client, monkeypatch, histotechnologist, supervisor, case, parts, blocks, slide, he, route
):
    client.force_login(histotechnologist)
    targets = {
        "cut": [blocks[0].pk],
        "prepare": [parts[0].pk],
        "cut-again": [slide.pk],
        "cut-case": [],
    }
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    address = url(route, case.pk, *targets[route])
    data = rendered_inputs(client.get(address).content.decode())
    rename(supervisor, he, "Intermediate bench stain")
    owner = staining_views if route == "cut-again" else microtomy_views
    service = {
        "cut": "cut_slides",
        "prepare": "prepare_from_part",
        "cut-case": "cut_slides",
        "cut-again": "cut_again",
    }[route]
    after_refusal(
        monkeypatch, owner, service, lambda: rename(supervisor, he, "Current bench stain")
    )
    answer = client.post(address, data)
    assert rendered_inputs(answer.content.decode())["stain"] == f"{he.pk}.3"
    text = main_text(answer)
    assert "Current bench stain" in text
    assert "It is now Intermediate bench stain" not in text


@pytest.mark.parametrize("invalid", [False, True])
def test_first_cut_redraw_accounts_for_a_block_added_while_the_form_was_open(
    client, histotechnologist, supervisor, case, blocks, parts, he, invalid
):
    client.force_login(histotechnologist)
    address = url("cut-case", case.pk)
    data = rendered_inputs(client.get(address).content.decode())
    data["cut-1-count"] = "" if invalid else "3"

    def colleague():
        cut(supervisor, case, blocks[0], 1, he)
        add_blocks(
            actor=supervisor,
            case_id=case.pk,
            part_id=parts[0].pk,
            first_number=3,
            blocks=["New example cassette"],
        )
        rename(supervisor, he, "Fresh bench stain")

    commit_elsewhere(colleague)
    page = client.post(address, data)
    offered = rendered_inputs(page.content.decode())
    assert offered["stain"] == f"{he.pk}.2" and offered["cut-0-count"] == data["cut-1-count"]
    assert not Slide.objects.filter(block=blocks[1]).exists()
    actual = {row.code for row in page.context["counts"]}
    # A new block need not be preselected, but the current list or message must account for it.
    assert "A3" in actual or "A3" in main_text(page), actual


def test_no_eligible_first_cuts_redirects_and_identifies_the_withdrawn_block(
    client, histotechnologist, supervisor, case, blocks, he
):
    cut(supervisor, case, blocks[0], 1, he)
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=blocks[1].pk,
        expected_revision=blocks[1].revision,
        reason="Empty example cassette.",
    )
    client.force_login(histotechnologist)
    answer = client.get(url("cut-case", case.pk), follow=True)
    assert answer.status_code == 200
    assert not Slide.objects.filter(block=blocks[1]).exists()
    assert "Withdrawn" in main_text(answer)
    notices = [str(m) for m in answer.context["messages"]]
    assert notices and all(case.number in m for m in notices)
    assert answer.redirect_chain == [(url("slides", case.pk), 302)]
    assert not answer.context["uncut"]
    assert not button(answer, "Record slides")
    # The Slides help explicitly excludes withdrawn blocks from the header count.


def test_completed_recut_after_a_field_error_has_no_fields_to_correct(
    client, monkeypatch, histotechnologist, supervisor, case, slide, he
):
    reject(supervisor, case, slide, replace=True)
    client.force_login(histotechnologist)
    address = url("cut-again", case.pk, slide.pk)
    data = rendered_inputs(client.get(address).content.decode())
    data["stain"] = ""
    validate = forms.RecutForm.is_valid
    done = False

    def validate_after_recut(form):
        nonlocal done
        if not done:
            done = True
            commit_elsewhere(
                lambda: cut_again(
                    actor=supervisor, case_id=case.pk, slide_id=slide.pk, first=2, stain=he.pk
                )
            )
        return validate(form)

    monkeypatch.setattr(forms.RecutForm, "is_valid", validate_after_recut)
    answer = client.post(address, data)
    assert not button(answer, "Record the slide") and "A1-2" in main_text(answer)
    assert 'name="stain"' not in answer.content.decode()
    assert "highlighted field" not in main_text(answer)


@pytest.mark.parametrize("route", ["cut", "cut-case"])
def test_ignored_stain_is_not_reported_as_a_field_error_on_an_unstained_cut(
    client, supervisor, histotechnologist, case, blocks, he, route
):
    client.force_login(histotechnologist)
    address = url(route, case.pk, *([blocks[0].pk] if route == "cut" else []))
    data = rendered_inputs(client.get(address).content.decode())
    count_field = "count" if route == "cut" else "cut-0-count"
    data.update(kind="unstained")
    data[count_field] = ""
    rename(supervisor, he, "Renamed bench stain")
    page = client.post(address, data)
    assert page.status_code == 200
    assert not Slide.objects.exists()
    assert "stain" not in page.context["form"].errors
    assert "The stain was changed" not in main_text(page)
