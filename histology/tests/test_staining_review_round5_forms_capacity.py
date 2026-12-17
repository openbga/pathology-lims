"""The capacity boundary of a source must also hold on the steps leading into a replacement."""

import pytest

from cases.status import status_of
from catalog.selectors import current_revision
from histology import microtomy_views
from histology.microtomy import MAX_SLIDE_NUMBER
from histology.models import Slide
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review import commit_elsewhere
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_cutting import rename
from histology.tests.test_staining_review_round3_redraw import button, main_text
from histology.tests.test_staining_review_round4_number_limit import fill_source

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db(transaction=True)


def fill_unstained(block, actor, last):
    first = Slide.objects.filter(block=block).count() + 1
    for start in range(first, last + 1, 500):
        Slide.objects.bulk_create(
            [
                Slide(part_id=block.part_id, block=block, number=i, kind="unstained", cut_by=actor)
                for i in range(start, min(start + 500, last + 1))
            ]
        )


@pytest.mark.parametrize("last_number_already_taken", [True, False])
def test_a_rejection_cannot_create_a_replacement_the_case_can_never_complete(
    client,
    supervisor,
    case,
    blocks,
    slide,
    ready,
    he,
    last_number_already_taken,
):
    block = blocks[0]
    fill_unstained(block, supervisor, MAX_SLIDE_NUMBER - (0 if last_number_already_taken else 1))
    assert status_of(supervisor, case) == "ready_for_review"
    client.force_login(supervisor)
    address = url("reject", case.pk, slide.pk)
    opened = client.get(address)
    data = rendered_inputs(opened.content.decode())
    data.update(reason="Synthetic fold.", to_cut_again="yes")
    reply = client.post(address, data)
    slide.refresh_from_db()
    if last_number_already_taken:
        if slide.rejected_at is None:
            assert reply.status_code == 200 and status_of(supervisor, case) == "ready_for_review"
            # Declining a replacement remains a legitimate correction.
            assert client.post(address, {**data, "to_cut_again": "no"}).status_code == 302
            return
    else:
        assert reply.status_code == 302 and slide.to_cut_again
        # A regular cut must leave one number available for the required replacement.
        cut_address = url("cut", case.pk, block.pk)
        cut_data = rendered_inputs(client.get(cut_address).content.decode())
        # A retired page carries no number (round 5, Z5): the last number is posted as a stale
        # page would have it.
        assert not cut_data.get("first")
        cut_data["first"] = str(MAX_SLIDE_NUMBER)
        client.post(cut_address, {**cut_data, "kind": "unstained", "count": "1"})
    assert status_of(supervisor, case) == "in_histology"
    replacement_address = url("cut-again", case.pk, slide.pk)
    replacement = client.get(replacement_address, follow=True)
    assert button(replacement, "Record the slide"), (
        "An irreversible rejection now holds a formerly ready case, with no possible "
        "replacement at the required source.",
        Slide.objects.filter(block=block).count(),
    )
    fields = rendered_inputs(replacement.content.decode())
    assert client.post(replacement_address, fields).status_code == 302
    assert Slide.objects.filter(replaces=slide, block=block).exists()


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_retired_get_uses_one_catalog_reading_for_the_default_and_its_options(
    client,
    monkeypatch,
    supervisor,
    histotechnologist,
    case,
    parts,
    blocks,
    he,
    route,
):
    part = parts[0]
    block = blocks[0] if route == "cut" else None
    fill_source(part, block, current_revision(he), supervisor, 1, MAX_SLIDE_NUMBER)
    client.force_login(histotechnologist)
    address = url(route, case.pk, block.pk if block else part.pk)
    # Commit a rename immediately after the database reading in which the unbound form
    # got its default. The old and new catalog each offer HE as the one default.
    original = microtomy_views.retire_drawn

    def interleave(form, message):
        commit_elsewhere(lambda: rename(supervisor, he, "New synthetic routine stain"))
        return original(form, message)

    monkeypatch.setattr(microtomy_views, "retire_drawn", interleave)
    page = client.get(address)
    assert page.status_code == 200 and page.context["retired"]
    data = rendered_inputs(page.content.decode())
    assert str(MAX_SLIDE_NUMBER) in main_text(page)
    if "stain" not in data:
        return  # A read-only explanation can omit the catalog control entirely.
    assert data["stain"] in (f"{he.pk}.1", f"{he.pk}.2"), (
        "Both readings offer and select HE; the rendered form selected neither revision.",
        page.context["form"]["stain"].value(),
        page.context["form"].fields["stain"].choices,
    )


@pytest.mark.parametrize("route", ["cut", "prepare"])
def test_retired_post_never_reissues_a_number_already_taken(
    client,
    supervisor,
    histotechnologist,
    case,
    parts,
    blocks,
    he,
    route,
):
    part = parts[0]
    block = blocks[0] if route == "cut" else None
    fill_source(part, block, current_revision(he), supervisor, 1, MAX_SLIDE_NUMBER - 1)
    client.force_login(histotechnologist)
    address = url(route, case.pk, block.pk if block else part.pk)
    original = rendered_inputs(client.get(address).content.decode())
    assert original["first"] == str(MAX_SLIDE_NUMBER)
    fill_source(part, block, current_revision(he), supervisor, MAX_SLIDE_NUMBER, MAX_SLIDE_NUMBER)
    retired = client.post(address, original)
    assert retired.status_code == 200 and retired.context["retired"]
    returned = rendered_inputs(retired.content.decode()).get("first")
    assert returned in (None, "", str(MAX_SLIDE_NUMBER + 1)), (
        "The last slide was already recorded before the redraw, but its hidden numbering "
        "claim still says this number is available.",
        returned,
    )
