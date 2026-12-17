"""What a withdrawn block's cut form still tells the operator at the bench."""

import pytest

from histology import forms, microtomy_views
from histology.models import Slide
from histology.services import withdraw_block
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import button, main_text

blocks = bench.blocks
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("valid", [False, True])
def test_withdrawn_block_no_longer_gives_a_first_number_to_write_on_slides(
    client, monkeypatch, supervisor, histotechnologist, case, blocks, he, valid
):
    address = url("cut", case.pk, blocks[0].pk)
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(address).content.decode())
    data.update(count="3" if valid else "", kind="level")
    owner, name = (microtomy_views, "cut_slides") if valid else (forms.CutForm, "is_valid")
    original = getattr(owner, name)
    finished = False

    def racing(*args, **kwargs):
        nonlocal finished
        if not finished:
            finished = True
            commit_elsewhere(
                lambda: withdraw_block(
                    actor=supervisor,
                    case_id=case.pk,
                    block_id=blocks[0].pk,
                    expected_revision=blocks[0].revision,
                    reason="Empty example cassette.",
                )
            )
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, racing)
    retired = client.post(address, data)
    assert retired.status_code == 200 and not button(retired, "Record slides")
    text = main_text(retired)
    assert "withdrawn" in text.lower()
    assert not Slide.objects.filter(block=blocks[0]).exists()
    assert "The slides are numbered from A1-1 on" not in text


def test_retired_block_redraw_explains_the_withdrawal_after_a_stain_refusal(
    client, monkeypatch, supervisor, histotechnologist, case, blocks, he
):
    from catalog.services import update_stain
    from histology.tests.test_staining_review_round3_redraw import after_refusal

    block = blocks[0]
    client.force_login(histotechnologist)
    address = url("cut", case.pk, block.pk)
    data = rendered_inputs(client.get(address).content.decode())
    update_stain(
        actor=supervisor,
        stain_id=he.pk,
        expected_revision=he.revision,
        name="Revised example stain",
        reason="Catalog update.",
    )
    after_refusal(
        monkeypatch,
        microtomy_views,
        "cut_slides",
        lambda: withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=block.revision,
            reason="Empty example cassette.",
        ),
    )
    page = client.post(address, data)
    assert page.context["target"].withdrawn and not button(page, "Record slides")
    assert not Slide.objects.filter(block=block).exists()
    assert "withdrawn" in main_text(page).lower()
