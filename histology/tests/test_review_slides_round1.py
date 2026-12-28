"""The review of slides (round 1, rev-slides) and the cases next to each finding: R1 test databases
emptied with the tables that reference them; R2 the whole-case form after a refusal; R3 the block
and part forms redrawn from a fresh reading; R4 a demonstration case marked on every cutting form
and message; R5 an unstained cut ignores the stain left filled in; and the open question decided:
a stain changed while the form is open is refused, not recorded silently. Synthetic data only."""

import re
from pathlib import Path

import pytest
from django.urls import reverse

from catalog.models import Stain
from catalog.services import update_stain
from histology import microtomy_views
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide, SlideKind
from histology.services import gross_part, withdraw_block
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db

MARKS = (b"(demonstration)", b"Demonstration record")


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


def rendered_inputs(html):
    """What a browser sends back from the page: inputs, and the selected option of each select."""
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


def retire(supervisor, stain):
    stain = Stain.objects.get(pk=stain.pk)
    update_stain(
        actor=supervisor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="Not used",
        name=stain.name,
        kind=stain.kind,
        needs_control=False,
        note="",
        is_default=False,
        is_active=False,
    )


def make_default(supervisor, stain):
    stain = Stain.objects.get(pk=stain.pk)
    update_stain(
        actor=supervisor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="New default",
        name=stain.name,
        kind=stain.kind,
        needs_control=False,
        note="",
        is_default=True,
        is_active=True,
    )


# --- R1 -----------------------------------------------------------------------------------------


def test_every_test_that_empties_tables_takes_the_tables_that_reference_them():
    """A TRUNCATE in a test names its own tables; CASCADE takes the tables that reference them,
    as the database's foreign keys say, so a later app's table never breaks the test."""
    root = Path(__file__).resolve().parents[2]
    statements = []
    for path in root.glob("*/tests/*.py"):
        text = path.read_text()
        for found in re.finditer(r'execute\(\s*f?"TRUNCATE(.*?)\)', text, re.S):
            statements.append((path.name, found.group(1)))
    assert statements
    assert [name for name, sql in statements if "CASCADE" not in sql] == []


# --- R2 -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("meanwhile", ["cut", "withdrawn"])
def test_the_whole_case_form_recovers_after_a_block_is_taken_meanwhile(
    client, histotechnologist, supervisor, assistant, case, blocks, he, pas, meanwhile
):
    url = reverse("histology:cut-case", args=[case.pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"kind": "level", "stain": f"{pas.pk}.1", "cut-1-count": "3"})
    if meanwhile == "cut":
        cut_slides(
            actor=supervisor,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="initial",
            stain=he,
        )
    else:
        withdraw_block(
            actor=assistant,
            case_id=case.pk,
            block_id=blocks[0].pk,
            expected_revision=1,
            reason="Empty cassette",
        )
    first = client.post(url, data)
    assert first.status_code == 200
    html = first.content.decode()
    assert "Left out" in html and "A1" in html
    rows = [
        (row["block"].value(), row["first"].value(), row["count"].value(), row.code)
        for row in first.context["counts"].forms
    ]
    assert rows == [(str(blocks[1].pk), "1", "3", "A2")]  # A2 kept as typed, A1 left out
    again = rendered_inputs(html)
    assert again["kind"] == "level" and again["stain"] == f"{pas.pk}.1"
    answer = client.post(url, again)
    assert answer.status_code == 302
    assert list(Slide.objects.filter(block=blocks[1]).values_list("number", flat=True)) == [1, 2, 3]


# --- R3 -----------------------------------------------------------------------------------------


def test_the_block_form_after_a_refusal_shows_the_numbers_as_they_are_now(
    client, histotechnologist, supervisor, case, blocks, he, monkeypatch
):
    real = microtomy_views.cut_slides
    raced = []

    def racing(**kwargs):
        if not raced:
            raced.append(True)
            real(
                actor=supervisor,
                case_id=case.pk,
                cuts=[Cut(blocks[0].pk, 1, 1)],
                kind="initial",
                stain=he,
            )
        return real(**kwargs)

    monkeypatch.setattr(microtomy_views, "cut_slides", racing)
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    client.force_login(histotechnologist)
    answer = client.post(
        url, {"first": "1", "count": "1", "kind": "initial", "stain": f"{he.pk}.1"}
    )
    assert answer.status_code == 200
    assert "A1-2" in str(answer.context["form"].errors)
    assert answer.context["note"].startswith("The slides are numbered from A1-2 on")
    resent = rendered_inputs(answer.content.decode())
    assert resent["first"] == "2"
    assert client.post(url, resent).status_code == 302
    assert list(blocks[0].slides.values_list("number", flat=True)) == [1, 2]


def test_the_part_form_after_a_refusal_shows_the_numbers_as_they_are_now(
    client, histotechnologist, supervisor, case, parts, blocks, he, monkeypatch
):
    real = microtomy_views.prepare_from_part
    raced = []

    def racing(**kwargs):
        if not raced:
            raced.append(True)
            real(
                actor=supervisor,
                case_id=case.pk,
                part_id=parts[0].pk,
                first=1,
                count=1,
                kind="touch",
                stain=he,
            )
        return real(**kwargs)

    monkeypatch.setattr(microtomy_views, "prepare_from_part", racing)
    url = reverse("histology:prepare", args=[case.pk, parts[0].pk])
    client.force_login(histotechnologist)
    answer = client.post(url, {"first": "1", "count": "1", "kind": "smear", "stain": f"{he.pk}.1"})
    assert answer.status_code == 200
    assert answer.context["note"].startswith("The slides are numbered from A-2 on")
    resent = rendered_inputs(answer.content.decode())
    assert resent["first"] == "2"
    assert client.post(url, resent).status_code == 302


# --- R4 -----------------------------------------------------------------------------------------


@pytest.fixture
def demo_case(accessioner, assistant, accession_args, demonstration_patient):
    case = accession_case(
        actor=accessioner, demonstration=True, **accession_args(patient=demonstration_patient)
    )
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=case.parts.get().pk,
        description="Demonstration description.",
        submission="entire",
        tissue_kept=False,
        blocks=["One", "Two"],
    )
    return case


def test_every_microtomy_page_naming_a_demonstration_case_marks_it(
    client, histotechnologist, demo_case, he
):
    part = demo_case.parts.get()
    block = Block.objects.filter(part=part).order_by("number").first()
    client.force_login(histotechnologist)
    unmarked = []
    for name, url in {
        "queue": reverse("histology:microtomy"),
        "slides": reverse("histology:slides", args=[demo_case.pk]),
        "cut": reverse("histology:cut", args=[demo_case.pk, block.pk]),
        "prepare": reverse("histology:prepare", args=[demo_case.pk, part.pk]),
        "cut-case": reverse("histology:cut-case", args=[demo_case.pk]),
    }.items():
        page = client.get(url).content
        assert demo_case.number.encode() in page, name
        if not any(mark in page for mark in MARKS):
            unmarked.append(name)
    assert unmarked == []


def test_the_whole_case_message_marks_a_demonstration_case(
    client, histotechnologist, demo_case, he
):
    client.force_login(histotechnologist)
    url = reverse("histology:cut-case", args=[demo_case.pk])
    data = rendered_inputs(client.get(url).content.decode())
    answer = client.post(url, data, follow=True)
    texts = [str(message) for message in answer.context["messages"]]
    assert f"2 slides cut for {demo_case.number} (demonstration)." in texts


def test_a_case_that_is_not_a_demonstration_is_not_marked(
    client, histotechnologist, case, blocks, he
):
    client.force_login(histotechnologist)
    page = client.get(reverse("histology:cut", args=[case.pk, blocks[0].pk])).content
    assert not any(mark in page for mark in MARKS)


# --- R5 -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("form", ["cut", "cut-case"])
def test_an_unstained_cut_ignores_a_stain_retired_meanwhile(
    client, histotechnologist, supervisor, case, blocks, he, pas, form
):
    url = (
        reverse("histology:cut", args=[case.pk, blocks[0].pk])
        if form == "cut"
        else reverse("histology:cut-case", args=[case.pk])
    )
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    assert data["stain"] == f"{he.pk}.1"  # the default, filled in
    make_default(supervisor, pas)
    retire(supervisor, he)
    data["kind"] = "unstained"
    answer = client.post(url, data)
    assert answer.status_code == 302, answer.context["form"].errors
    assert Slide.objects.exists()
    assert not Slide.objects.filter(stain_revision__isnull=False).exists()


# --- The open question: a stain changed while the form is open ------------------------------------


def test_a_stain_changed_while_the_form_is_open_is_refused_and_shown_as_it_is_now(
    client, histotechnologist, supervisor, case, blocks, he, pas
):
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    client.force_login(histotechnologist)
    data = rendered_inputs(client.get(url).content.decode())
    data.update({"kind": "level", "stain": f"{pas.pk}.1"})
    update_stain(
        actor=supervisor,
        stain_id=pas.pk,
        expected_revision=pas.revision,
        reason="Diastase added",
        name="PAS with diastase",
        kind="special",
        needs_control=True,
        note="Digest first.",
        is_default=False,
        is_active=True,
    )
    answer = client.post(url, data)
    assert answer.status_code == 200
    assert "PAS with diastase (PAS)" in str(answer.context["form"].errors)
    assert not Slide.objects.exists()
    resent = rendered_inputs(answer.content.decode())
    assert resent["stain"] == f"{pas.pk}.2"  # the select now offers the stain as it is
    assert client.post(url, resent).status_code == 302
    assert Slide.objects.get().stain_revision.sequence == 2


def test_the_service_refuses_a_stain_revision_the_form_did_not_show(
    histotechnologist, supervisor, case, blocks, he
):
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError, match="changed in the catalog"):
        cut_slides(
            actor=histotechnologist,
            case_id=case.pk,
            cuts=[Cut(blocks[0].pk, 1, 1)],
            kind="initial",
            stain=he.pk,
            stain_seen=2,
        )
    made = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(blocks[0].pk, 1, 1)],
        kind="initial",
        stain=he.pk,
        stain_seen=1,
    )
    assert made[0].stain_revision.sequence == 1


@pytest.mark.parametrize("value", ["12", "x.1", "1.0", "0.1", "1.2.3", "99999999999999999999.1"])
def test_a_malformed_stain_value_is_an_ordinary_refusal(
    client, histotechnologist, case, blocks, he, value
):
    client.force_login(histotechnologist)
    url = reverse("histology:cut", args=[case.pk, blocks[0].pk])
    answer = client.post(url, {"first": "1", "count": "1", "kind": "initial", "stain": value})
    assert answer.status_code == 200
    assert "stain" in answer.context["form"].errors
    assert not Slide.objects.exists()


# --- Seed ---------------------------------------------------------------------------------------


def test_the_seed_says_why_it_left_the_demonstration_slides_out(monkeypatch):
    from io import StringIO

    from django.core.management import call_command

    import cytology.seed
    import further_work.seed
    from cases.seed import DEMO_OUTSIDE_MIXED
    from catalog import selectors
    from catalog.models import Stain as Stains
    from tests.test_demo_seed import SHARED

    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    # These two seeds hold the function under their own name. Both are imported before the patch,
    # so that the test does not depend on the tests before it or change the ones after it.
    for module in (selectors, cytology.seed, further_work.seed):
        monkeypatch.setattr(module, "default_stain", lambda: None)
    out = StringIO()
    call_command("seed_demo", stdout=out)
    assert "Skipped the demonstration slides: no default stain." in out.getvalue()
    # No slides were cut locally. The outside consultation arrives with two slides.
    expected = (DEMO_OUTSIDE_MIXED, SlideKind.RECEIVED, None, None)
    assert list(
        Slide.objects.values_list(
            "part__case__submitter_reference", "kind", "cut_at", "stain_revision_id"
        )
    ) == [expected, expected]
    assert Stains.objects.exists()
