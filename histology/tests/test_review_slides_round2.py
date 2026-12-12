"""The fix confirmation of slides (round 2, rev-slides) and its neighbours: R6, a form drawn again
after a refusal for another reason never moves the person's stain past a change they have not been
shown. The page says what changed (the control slide and the note too, which leave the name as it
was), and only then does the resend record the new revision. Synthetic data only."""

import re

import pytest
from django.urls import reverse

from catalog.models import Stain
from catalog.services import create_stain, update_stain
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide

pytestmark = pytest.mark.django_db

CHANGED = "The stain was changed in the catalog after this page was drawn"


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


def rendered_inputs(html):
    data = {}
    for tag in re.findall(r"<input[^>]*>", html):
        name = re.search(r'name="([^"]+)"', tag)
        value = re.search(r'value="([^"]*)"', tag)
        if name and name.group(1) != "csrfmiddlewaretoken":
            data[name.group(1)] = value.group(1) if value else ""
    for name, body in re.findall(r'<select[^>]*name="([^"]+)"[^>]*>(.*?)</select>', html, re.S):
        chosen = re.search(r'<option value="([^"]*)"[^>]*selected', body)
        data[name] = chosen.group(1) if chosen else ""
    return data


def edit(supervisor, stain, **changes):
    stain = Stain.objects.get(pk=stain.pk)
    data = dict(
        name=stain.name,
        kind=stain.kind,
        needs_control=stain.needs_control,
        note=stain.note,
        is_default=stain.is_default,
        is_active=stain.is_active,
    )
    data.update(changes)
    update_stain(
        actor=supervisor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="Review edit",
        **data,
    )


def stain_errors(answer):
    return [str(error) for error in answer.context["form"].errors.get("stain", [])]


def test_numbers_moved_and_stain_changed_the_redraw_says_so_before_the_resend(
    client, histotechnologist, supervisor, case, blocks, pas
):
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"stain": f"{pas.pk}.1", "kind": "level"})
    cut_slides(actor=supervisor, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained")
    edit(supervisor, pas, needs_control=True, note="Run a control slide with every batch.")
    first = client.post(url, data)
    assert first.status_code == 200
    said = stain_errors(first)
    assert len(said) == 1 and said[0].startswith(CHANGED)
    assert "with a control slide" in said[0] and "Run a control slide with every batch." in said[0]
    again = rendered_inputs(first.content.decode())
    assert again["stain"] == f"{pas.pk}.2"  # moved together with the message, not without it
    assert client.post(url, again).status_code == 302
    assert Slide.objects.get(block=blocks[0], number=2).stain_revision.sequence == 2


def test_an_invalid_form_and_a_stain_change_the_redraw_says_so(
    client, histotechnologist, supervisor, case, parts, he, pas
):
    url = reverse("histology:prepare", args=[case.pk, parts[0].pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"stain": f"{pas.pk}.1", "kind": "smear", "count": "99"})
    edit(supervisor, pas, note="New fixation step.")
    first = client.post(url, data)
    errors = first.context["form"].errors
    assert "count" in errors and stain_errors(first)[0].startswith(CHANGED)
    assert "New fixation step." in stain_errors(first)[0]
    assert not Slide.objects.exists()
    again = rendered_inputs(first.content.decode())
    again["count"] = "1"
    assert client.post(url, again).status_code == 302
    assert Slide.objects.get().stain_revision.sequence == 2


def test_whole_case_block_taken_and_stain_changed_the_redraw_says_so(
    client, histotechnologist, supervisor, case, blocks, he, pas
):
    url = reverse("histology:cut-case", args=[case.pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"stain": f"{pas.pk}.1", "kind": "initial"})
    cut_slides(actor=supervisor, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained")
    edit(supervisor, pas, note="Changed while the form was open.")
    first = client.post(url, data)
    assert first.status_code == 200
    assert stain_errors(first) and stain_errors(first)[0].startswith(CHANGED)
    again = rendered_inputs(first.content.decode())
    assert again["stain"] == f"{pas.pk}.2"
    assert client.post(url, again).status_code == 302
    assert Slide.objects.get(block=blocks[1]).stain_revision.sequence == 2


# --- Neighbours -----------------------------------------------------------------------------------


def test_the_stains_own_refusal_says_it_once(
    client, histotechnologist, supervisor, case, blocks, pas
):
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"stain": f"{pas.pk}.1", "kind": "level"})
    edit(supervisor, pas, name="PAS with diastase")
    first = client.post(url, data)
    said = stain_errors(first)
    assert len(said) == 1 and "PAS with diastase (PAS)" in said[0]


@pytest.mark.parametrize("kind", ["ihc", "ish"])
def test_marker_metadata_only_change_shows_the_new_revision_before_resubmission(
    client, histotechnologist, supervisor, case, blocks, kind
):
    stain = create_stain(
        actor=supervisor,
        name="Synthetic marker",
        code="EX-MARKER",
        kind=kind,
        needs_control=True,
        note="Example general note.",
    )
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    client.force_login(histotechnologist)
    page = client.get(url)
    assert b"Synthetic marker (EX-MARKER), revision 1" in page.content
    data = rendered_inputs(page.content.decode())
    data.update({"stain": f"{stain.pk}.1", "kind": "level", "count": "2"})

    edit(supervisor, stain, clone="New synthetic clone")
    refused = client.post(url, data)
    assert refused.status_code == 200
    assert not Slide.objects.exists()
    (message,) = stain_errors(refused)
    assert "Synthetic marker (EX-MARKER), revision 2" in message
    assert "In Reference data, open Stains and review Revision 2 for EX-MARKER" in message
    assert "Example general note." in message and "with a control slide" in message
    assert "Synthetic marker (EX-MARKER), revision 2" in refused.content.decode()

    catalog = reverse("catalog:stain-revision", args=[stain.pk, 2])
    assert b"New synthetic clone" in client.get(catalog).content
    resent = rendered_inputs(refused.content.decode())
    assert resent["stain"] == f"{stain.pk}.2" and resent["count"] == "2"
    assert client.post(url, data).status_code == 200
    assert not Slide.objects.exists()
    assert client.post(url, resent).status_code == 302
    assert list(
        Slide.objects.order_by("number").values_list("stain_revision__sequence", flat=True)
    ) == [2, 2]


def test_a_redraw_with_the_stain_unchanged_says_nothing_of_it(
    client, histotechnologist, supervisor, case, blocks, pas
):
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"stain": f"{pas.pk}.1", "kind": "level"})
    cut_slides(actor=supervisor, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained")
    first = client.post(url, data)
    assert first.status_code == 200 and stain_errors(first) == []
    again = rendered_inputs(first.content.decode())
    assert again["stain"] == f"{pas.pk}.1"
    assert client.post(url, again).status_code == 302


def test_an_invalid_whole_case_form_says_the_stain_changed(
    client, histotechnologist, supervisor, case, blocks, he, pas
):
    url = reverse("histology:cut-case", args=[case.pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"stain": f"{pas.pk}.1", "kind": "initial", "cut-0-count": "99"})
    edit(supervisor, pas, note="Changed while the form was open.")
    first = client.post(url, data)
    assert first.status_code == 200 and not Slide.objects.exists()
    assert stain_errors(first) and stain_errors(first)[0].startswith(CHANGED)
    again = rendered_inputs(first.content.decode())
    assert again["stain"] == f"{pas.pk}.2" and again["kind"] == "initial"
    again["cut-0-count"] = "1"
    assert client.post(url, again).status_code == 302
    assert {slide.stain_revision.sequence for slide in Slide.objects.all()} == {2}


def test_the_service_alone_refuses_a_claim_sent_back_unchanged(
    client, histotechnologist, supervisor, case, blocks, he, pas
):
    """A form posted again with the old claim (a second tab, a scripted resend) is refused by the
    stain's own check, which says what changed."""
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"stain": f"{pas.pk}.1", "kind": "level"})
    edit(supervisor, pas, needs_control=True)
    answer = client.post(url, data)
    assert answer.status_code == 200 and stain_errors(answer)[0].startswith(CHANGED)
    assert "with a control slide" in stain_errors(answer)[0]
    assert not Slide.objects.exists()
