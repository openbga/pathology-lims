"""Independent checks of diagnosis pages with synthetic data and authorized staff."""

from contextlib import contextmanager

import pytest
from django.test.html import parse_html
from django.urls import reverse

from cases.selectors import case_facts
from histology.microtomy import Cut, cut_slides
from histology.models import Block
from histology.services import gross_part
from histology.tests.helpers import accession_case
from signout import diagnosis_views
from signout.models import Diagnosis, DiagnosisRevision
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - ordinary synthetic case and staff fixtures
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic fixtures
from signout.tests.diagnosis_helpers import change, draft, post_diagnosis, remove

pytestmark = pytest.mark.django_db


def descendants(node, tag):
    for child in node.children:
        if not isinstance(child, str):
            if child.name == tag:
                yield child
            yield from descendants(child, tag)


def content(node):
    return " ".join(child if isinstance(child, str) else content(child) for child in node.children)


def main(response):
    assert response.status_code == 200
    return next(descendants(parse_html(response.content.decode()), "main"))


def panel(response, heading):
    return next(
        section
        for section in descendants(main(response), "section")
        if any(content(h2) == heading for h2 in descendants(section, "h2"))
    )


def url(route, case, saved=None):
    return reverse("signout:" + route, args=[case.pk] + ([saved.pk] if saved else []))


def post_fields(parts, revision, **changes):
    return {
        "parts": parts,
        "revision": revision,
        "text": "Synthetic diagnosis.",
        "microscopic": "Synthetic description.",
        "comment": "Synthetic comment.",
        **changes,
    }


def test_history_retains_all_three_narratives_after_change_and_removal(
    client, supervisor, pathologist, mine, ids
):
    first = draft(
        pathologist,
        mine,
        ids,
        "First diagnosis.",
        microscopic="Earlier features.",
        comment="Earlier interpretation.",
    )
    second = change(
        pathologist,
        first,
        ids,
        "Second diagnosis.",
        microscopic="Later features.",
        comment="Later interpretation.",
    )
    remove(pathologist, second)
    client.force_login(supervisor)
    history = panel(client.get(url("case", mine)), "Draft history")
    entries = [content(row) for row in descendants(history, "li")]
    assert len(entries) == 3
    missing = [
        word
        for row, words in zip(
            entries,
            [
                ("First diagnosis.", "Earlier features.", "Earlier interpretation."),
                ("Second diagnosis.", "Later features.", "Later interpretation."),
                ("removed",),
            ],
            strict=True,
        )
        for word in words
        if word not in row
    ]
    assert not missing, f"Saved revision wording missing from its history entry: {missing}"


def test_edit_post_after_removal_returns_entered_text_without_reviving_draft(
    client, pathologist, mine, ids
):
    saved = draft(pathologist, mine, ids[:1])
    client.force_login(pathologist)
    edit = url("diagnosis-edit", mine, saved)
    version = client.get(edit).context["form"]["revision"].value()
    assert (
        client.post(url("diagnosis-remove", mine, saved), {"revision": version}).status_code == 302
    )
    data = post_fields(ids[:1], version)
    response = post_diagnosis(client, edit, data)
    saved.refresh_from_db()
    assert saved.removed_at is not None and DiagnosisRevision.objects.count() == 2
    # The same pathologist still has the case and may read their own submitted typing.
    body = response.content.decode()
    assert all(data[field] in body for field in ("text", "microscopic", "comment")), (
        f"Ordinary stale edit discarded the submitted narratives (HTTP {response.status_code})"
    )
    assert "removed" in body.lower()


def test_ordinary_validation_does_not_say_another_save_happened(client, pathologist, mine, ids):
    saved = draft(pathologist, mine, ids[:1])
    client.force_login(pathologist)
    response = post_diagnosis(
        client, url("diagnosis-edit", mine, saved), post_fields(ids[:1], 1, text="")
    )
    form_errors = [
        content(node)
        for node in descendants(main(response), "ul")
        if dict(node.attributes).get("id") == "id_text_error"
    ]
    assert any("required" in message.lower() for message in form_errors), form_errors
    assert DiagnosisRevision.objects.count() == 1
    notices = [
        content(node)
        for node in descendants(main(response), "div")
        if dict(node.attributes).get("role") == "status"
    ]
    assert not any("Saved meanwhile" in notice for notice in notices), notices


@pytest.mark.parametrize(
    ("field", "limit"), [("text", 4000), ("microscopic", 10000), ("comment", 4000)]
)
def test_browser_line_endings_at_the_published_character_limit(
    client, pathologist, mine, ids, field, limit
):
    client.force_login(pathologist)
    typed = "x" * (limit - 2) + "\ny"
    # Textarea values use LF in the browser and CRLF in a form POST.
    posted = typed.replace("\n", "\r\n")
    data = post_fields(ids, 0, **{field: posted})
    response = post_diagnosis(client, url("diagnosis-new", mine), data)
    assert response.status_code == 302, response.context["form"].errors.as_text()
    assert getattr(Diagnosis.objects.get(), field) == typed


@pytest.mark.parametrize("route", ["diagnosis-new", "diagnosis-edit"])
def test_editor_shows_blocks_and_slides_of_the_part_while_writing(
    client, supervisor, pathologist, histotechnologist, case, grossed, parts, route
):
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    block = Block.objects.get(part=parts[0], number=1)
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(block.pk, 1, 1)], kind="unstained"
    )
    saved = draft(pathologist, case, [parts[0].pk]) if route == "diagnosis-edit" else None
    client.force_login(pathologist)
    text = content(panel(client.get(url("case", case)), "Specimen parts"))
    assert "A1-1" in text and "Bisected" in text
    editor = content(main(client.get(url(route, case, saved))))
    assert "A1-1" in editor and "Bisected" in editor, (
        "The editor omits the slide identifier and block contents shown on review."
    )


@pytest.mark.parametrize("route", ["diagnosis-new", "diagnosis-edit"])
def test_both_draft_actions_open_the_shared_editing_dialog(client, pathologist, mine, ids, route):
    saved = draft(pathologist, mine, ids[:1]) if route == "diagnosis-edit" else None
    client.force_login(pathologist)
    response = client.get(url(route, mine, saved), headers={"X-VR-Form": "1"})
    assert response.status_code == 200
    assert response.context["form_dialog"], f"{route} returns a full document to the editing dialog"


def test_gross_description_and_case_stage_agree_if_grossing_finishes_as_editor_opens(
    client, supervisor, pathologist, assistant, another_case, monkeypatch
):
    case = another_case  # One accessioned part, not grossed yet.
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    part = case.parts.get()
    client.force_login(pathologist)
    reading = diagnosis_views.one_reading
    description = "Second station completed the gross examination."
    before = case_facts(pathologist, case.pk).status

    @contextmanager
    def advance_between_readings():
        with reading():
            yield
        gross_part(
            actor=assistant,
            case_id=case.pk,
            part_id=part.pk,
            description=description,
            submission="none",
            tissue_kept=True,
            blocks=[],
        )

    monkeypatch.setattr(diagnosis_views, "one_reading", advance_between_readings)
    response = client.get(url("diagnosis-new", case))
    after = case_facts(pathologist, case.pk).status
    assert before != after
    stage = response.context["case"].status
    grossed = description in content(main(response))
    assert (stage, grossed) in {(before, False), (after, True)}, (
        f"Page mixed the {stage!r} stage with grossing completed={grossed}"
    )


@pytest.fixture
def bilateral(accessioner, accession_args, supervisor, pathologist, punch, formalin):
    case = accession_case(
        actor=accessioner,
        **accession_args(
            parts=[
                {
                    "site_text": "Forearm",
                    "procedure": punch,
                    "fixative": formalin,
                    "laterality": side,
                }
                for side in ("left", "right")
            ]
        ),
    )
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    return case


@pytest.mark.parametrize("route", ["diagnosis-new", "preview"])
def test_separately_recorded_specimen_side_identifies_bilateral_parts(
    client, pathologist, bilateral, route
):
    client.force_login(pathologist)
    review = content(panel(client.get(url("case", bilateral)), "Specimen parts"))
    assert "Left" in review and "Right" in review
    response = client.get(url(route, bilateral))
    if route == "diagnosis-new":
        node = main(response)
        source_labels = " ".join(content(label) for label in descendants(node, "label"))
        source_labels += " " + content(panel(response, "Specimen parts"))
    else:
        source_labels = content(panel(response, "Diagnosis"))
    assert "left" in source_labels.lower() and "right" in source_labels.lower(), (
        "Both part sources show only Forearm even though the case records opposite sides"
    )


@pytest.mark.parametrize("route", ["diagnosis-new", "diagnosis-edit", "preview"])
def test_new_workflow_breadcrumbs_lead_to_worklist_and_case(client, pathologist, mine, ids, route):
    saved = draft(pathologist, mine, ids[:1]) if route == "diagnosis-edit" else None
    client.force_login(pathologist)
    response = client.get(url(route, mine, saved))
    crumbs = response.context["crumbs"]
    assert [href for _, href in crumbs[:-1]] == [reverse("signout:worklist"), url("case", mine)]
    assert crumbs[-1][1] is None
    for _, href in crumbs[:-1]:
        assert client.get(href).status_code == 200


def test_removed_when_covered_elsewhere_an_edit_still_preserves_the_available_checkbox(
    client, pathologist, mine, ids
):
    owned = draft(pathologist, mine, ids[:1])
    client.force_login(pathologist)
    edit = url("diagnosis-edit", mine, owned)
    assert client.get(edit).status_code == 200
    draft(pathologist, mine, ids[1:], "Draft in second tab for B.")
    response = post_diagnosis(client, edit, post_fields(ids, 1))
    assert response.status_code == 200
    boxes = [
        dict(node.attributes)
        for node in descendants(main(response), "input")
        if dict(node.attributes).get("name") == "parts"
    ]
    assert [(box["value"], "checked" in box) for box in boxes] == [(str(ids[0]), True)]
    assert DiagnosisRevision.objects.count() == 2
