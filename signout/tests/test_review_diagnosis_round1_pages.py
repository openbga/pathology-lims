"""Neighbours of the first review's page findings (D01, D02, D04 to D10, D12 to D14): each finding's
siblings on the review page, the editor (Add and Change), Remove, the preview and the history.
Synthetic data only."""

from contextlib import contextmanager

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.test.html import parse_html
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.selectors import case_facts
from histology.microtomy import Cut, cut_slides
from histology.models import Block
from histology.services import gross_part, withdraw_block
from histology.tests.helpers import accession_case
from signout import diagnosis_views
from signout.models import Diagnosis, DiagnosisRevision
from signout.selectors import (
    case_drafts,
    draft_coverage,
    draft_history,
    draft_removal,
    pathologist_label,
)
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - synthetic case and staff fixtures
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and its part ids
from signout.tests.diagnosis_helpers import change, draft, post_diagnosis, remove

pytestmark = pytest.mark.django_db

NARRATIVE = {
    ("signout_diagnosis", "text"),
    ("signout_diagnosis", "microscopic"),
    ("signout_diagnosis", "comment"),
    ("signout_diagnosisrevision", "text"),
    ("signout_diagnosisrevision", "microscopic"),
    ("signout_diagnosisrevision", "comment"),
}


def url(route, case, saved=None):
    return reverse("signout:" + route, args=[case.pk] + ([saved.pk] if saved else []))


def elements(node):
    for child in node.children:
        if not isinstance(child, str):
            yield child
            yield from elements(child)


def text_of(node):
    words = " ".join(child if isinstance(child, str) else text_of(child) for child in node.children)
    return " ".join(words.split())


def page(response):
    assert response.status_code == 200, response.status_code
    return parse_html(response.content.decode())


def panel(response, heading):
    return next(
        node
        for node in elements(page(response))
        if node.name == "section"
        and any(text_of(h) == heading for h in elements(node) if h.name == "h2")
    )


def narrative_columns(captured):
    return {
        (table, column)
        for table, column in NARRATIVE
        if any(f'"{table}"."{column}"' in query["sql"] for query in captured.captured_queries)
    }


def posted(parts, revision, **fields):
    return {"parts": parts, "revision": revision, "text": "Typed diagnosis.", **fields}


# --- D05: what a status-only reader's pages read --------------------------------------------------


@pytest.mark.parametrize(
    ("route", "method", "status"),
    [
        ("case", "get", 200),
        ("preview", "get", 403),
        ("diagnosis-new", "get", 302),
        ("diagnosis-new", "post", 403),
        ("diagnosis-edit", "get", 302),
        ("diagnosis-edit", "post", 403),
        ("diagnosis-remove", "post", 403),
    ],
)
def test_a_status_only_reader_reads_no_wording_where_drafts_exist(
    client, billing, pathologist, mine, ids, route, method, status
):
    saved = draft(pathologist, mine, ids[:1], "Zzhidden.", microscopic="Zzm.", comment="Zzc.")
    remove(pathologist, change(pathologist, saved, ids[:1], "Zzhidden again."))
    other = draft(pathologist, mine, ids[1:], "Zzother.")
    client.force_login(billing)
    target = url(route, mine, other if route in {"diagnosis-edit", "diagnosis-remove"} else None)
    with CaptureQueriesContext(connection) as captured:
        response = getattr(client, method)(target, posted(ids, 1) if method == "post" else None)
    assert response.status_code == status
    assert not narrative_columns(captured)
    if route == "case":
        assert "A diagnosis is being drafted" in response.content.decode()


def test_wording_selectors_refuse_a_status_only_reader_and_coverage_reads_none(
    billing, pathologist, mine, ids
):
    from django.core.exceptions import PermissionDenied

    saved = draft(pathologist, mine, ids, "Zzhidden.")
    for read in (
        lambda: case_drafts(billing, mine.pk),
        lambda: draft_history(billing, mine.pk),
        lambda: draft_removal(billing, mine.pk, saved.pk),
    ):
        with pytest.raises(PermissionDenied):
            read()
    with CaptureQueriesContext(connection) as captured:
        (row,) = draft_coverage(billing, mine.pk)
    assert not narrative_columns(captured)
    assert (row.pk, row.part_pks, row.parts) == (saved.pk, tuple(ids), "A, B")
    # Round 2 (D05): a status-only reader learns which parts are covered, not the revision.
    assert not hasattr(row, "text") and not hasattr(row, "revision")


# --- D08: one reading for everything the editor shows ---------------------------------------------


def test_a_redrawn_editor_shows_its_stage_and_gross_description_from_one_reading(
    client, supervisor, pathologist, assistant, another_case, monkeypatch
):
    case = another_case  # One accessioned part, not grossed yet.
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    part = case.parts.get()
    client.force_login(pathologist)
    description = "Grossed while the refused form was on its way back."
    reading = diagnosis_views.one_reading
    calls = []

    @contextmanager
    def grossing_after_the_first_reading():
        with reading():
            yield
        calls.append(1)
        if len(calls) == 1:
            gross_part(
                actor=assistant,
                case_id=case.pk,
                part_id=part.pk,
                description=description,
                submission="none",
                tissue_kept=True,
                blocks=[],
            )

    monkeypatch.setattr(diagnosis_views, "one_reading", grossing_after_the_first_reading)
    response = post_diagnosis(client, url("diagnosis-new", case), posted([part.pk], 0, text=""))
    assert len(calls) == 2
    assert response.context["case"].status == case_facts(pathologist, case.pk).status
    assert description in response.content.decode()


def test_the_editor_reads_its_case_once(client, pathologist, mine, ids, monkeypatch):
    calls = []
    real = diagnosis_views.part_grossings

    def counted(*args):
        calls.append(args)
        return real(*args)

    monkeypatch.setattr(diagnosis_views, "part_grossings", counted)
    client.force_login(pathologist)
    assert client.get(url("diagnosis-new", mine)).status_code == 200
    assert len(calls) == 1


# --- D01, D02, D09: what the editor and the preview show beside a draft ---------------------------


def test_the_change_page_shows_each_parts_side_blocks_and_slides(
    client,
    supervisor,
    pathologist,
    histotechnologist,
    assistant,
    accessioner,
    accession_args,
    punch,
    formalin,
):
    case = accession_case(
        actor=accessioner,
        **accession_args(
            parts=[
                {"site_text": "Forearm", "procedure": punch, "fixative": formalin}
                | {"laterality": side}
                for side in ("left", "both")
            ]
        ),
    )
    a, b = case.parts.order_by("sequence")
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=a.pk,
        description="Left forearm punch.",
        submission="entire",
        tissue_kept=False,
        blocks=["Bisected", "Spare"],
    )
    spare = Block.objects.get(part=a, number=2)
    withdraw_block(
        actor=assistant,
        case_id=case.pk,
        block_id=spare.pk,
        reason="Example withdrawal.",
        expected_revision=spare.revision,
    )
    block = Block.objects.get(part=a, number=1)
    cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(block.pk, 1, 1)], kind="unstained"
    )
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    saved = draft(pathologist, case, [a.pk], "Left side finding.")
    client.force_login(pathologist)
    response = client.get(url("diagnosis-edit", case, saved))
    labels = [text_of(node) for node in elements(page(response)) if node.name == "label"]
    assert any("A · Forearm, left" in label for label in labels), labels
    assert any("B · Forearm, both sides" in label for label in labels), labels
    side = text_of(panel(response, "Specimen parts"))
    for expected in (
        "Left forearm punch.",
        "A1: Bisected",
        "A2: Spare (withdrawn)",
        "A1-1",
        "Unstained, kept in histology",
        "Both sides",
        "Not grossed yet",
    ):
        assert expected in side, expected


def test_a_single_part_preview_keeps_its_plain_gross_description_and_side(
    client, supervisor, pathologist, accessioner, accession_args, punch, formalin
):
    case = accession_case(
        actor=accessioner,
        **accession_args(
            parts=[
                {"site_text": "Forearm", "procedure": punch, "fixative": formalin}
                | {"laterality": side}
                for side in ("left", "not_applicable")
            ]
        ),
    )
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    a, b = case.parts.order_by("sequence")
    draft(pathologist, case, [a.pk], "Left only.")
    client.force_login(supervisor)
    report = panel(client.get(url("preview", case)), "Diagnosis")
    headings = [text_of(node) for node in elements(report) if node.name == "h3"]
    assert headings[0].startswith("A: Forearm, left") and headings[1].startswith("B: Forearm")
    assert "not applicable" not in headings[1].lower()
    terms = [text_of(node) for node in elements(report) if node.name == "dt"]
    assert terms.count("Gross description") == 2
    assert not any(", part" in term for term in terms)


def test_a_grouped_preview_labels_each_gross_description_with_its_part(
    client, pathologist, mine, ids
):
    draft(pathologist, mine, ids, "One finding.")
    client.force_login(pathologist)
    report = panel(client.get(url("preview", mine)), "Diagnosis")
    terms = [text_of(node) for node in elements(report) if node.name == "dt"]
    assert "Gross description, part A" in terms and "Gross description, part B" in terms
    assert "Gross description" not in terms


# --- D04: the history keeps the three narratives --------------------------------------------------


def test_each_history_entry_labels_its_narratives_and_marks_those_not_written(
    client, supervisor, pathologist, mine, ids
):
    saved = draft(pathologist, mine, ids, "Zzfirst.", comment="Zzearly comment.")
    remove(pathologist, change(pathologist, saved, ids, "Zzsecond.", microscopic="Zzseen."))
    client.force_login(supervisor)
    entries = [
        text_of(node)
        for node in elements(panel(client.get(url("case", mine)), "Draft history"))
        if node.name == "li"
    ]
    assert len(entries) == 3
    first, second, removal = entries
    assert "Diagnosis of parts A, B, revision 1" in first
    assert "Diagnosis: Zzfirst." in first and "Microscopic description: —" in first
    assert "Comment: Zzearly comment." in first
    assert "Microscopic description: Zzseen." in second and "Comment: —" in second
    assert "Diagnosis of parts A, B removed" in removal and "Zzsecond." in removal


# --- D06, D07: every way a form can be out of date ------------------------------------------------


def notices(response):
    return [
        text_of(node)
        for node in elements(page(response))
        if dict(node.attributes).get("role") == "status" and "Saved meanwhile" in text_of(node)
    ]


def test_a_stale_form_with_a_validation_error_says_both(client, pathologist, mine, ids):
    saved = draft(pathologist, mine, ids, "Original.")
    change(pathologist, saved, ids, "Saved elsewhere.")
    client.force_login(pathologist)
    response = post_diagnosis(client, url("diagnosis-edit", mine, saved), posted(ids, 1, text=""))
    (notice,) = notices(response)
    assert "revision 2" in notice and "Saved elsewhere." in notice
    form = response.context["form"]
    assert form["revision"].value() == "2" and "text" in form.errors
    assert "revision 2" in form.non_field_errors().as_text()


@pytest.mark.parametrize("claim", ["7", "0", "abc"])
def test_a_claim_the_page_never_wrote_is_out_of_date_without_a_saved_meanwhile_notice(
    client, pathologist, mine, ids, claim
):
    saved = draft(pathologist, mine, ids, "Original.")
    client.force_login(pathologist)
    response = post_diagnosis(
        client, url("diagnosis-edit", mine, saved), posted(ids, claim, text="Zzkept.")
    )
    assert not notices(response)
    assert "out of date" in response.context["form"].non_field_errors().as_text()
    assert response.context["form"]["revision"].value() == "1"
    assert "Zzkept." in response.content.decode()
    assert Diagnosis.objects.get().revision == 1


def test_an_edit_after_removal_whose_parts_were_taken_keeps_the_typing_with_nothing_to_save(
    client, pathologist, mine, ids
):
    saved = draft(pathologist, mine, ids, "Original.")
    remove(pathologist, saved)
    draft(pathologist, mine, ids, "Another draft took both parts.")
    client.force_login(pathologist)
    response = post_diagnosis(
        client,
        url("diagnosis-edit", mine, saved),
        posted(ids, 1, text="Zztyped.", microscopic="Zzseen.", comment="Zznote."),
    )
    body = response.content.decode()
    assert response.status_code == 200
    assert all(word in body for word in ("Zztyped.", "Zzseen.", "Zznote."))
    assert "removed meanwhile" in body and "Every part of this case is covered" in body
    assert "Save the diagnosis</button>" not in body
    assert Diagnosis.objects.filter(pk=saved.pk).get().revision == 2
    assert Diagnosis.objects.count() == 2


def test_an_edit_after_removal_saves_as_a_new_draft_of_the_free_parts(
    client, pathologist, mine, ids
):
    saved = draft(pathologist, mine, ids[:1], "Original.")
    remove(pathologist, saved)
    client.force_login(pathologist)
    response = post_diagnosis(
        client, url("diagnosis-edit", mine, saved), posted(ids[:1], 1, text="Zzkept.")
    )
    form = response.context["form"]
    assert response.context["action"] == url("diagnosis-new", mine)
    again = post_diagnosis(client, response.context["action"], {**form.data, "revision": "0"})
    assert again.status_code == 302
    new = Diagnosis.objects.exclude(pk=saved.pk).get()
    assert new.text == "Zzkept." and new.revision == 1
    assert Diagnosis.objects.get(pk=saved.pk).removed_at is not None


def test_a_case_past_review_meanwhile_keeps_the_typing_with_nothing_to_save(
    client, pathologist, mine, ids, request
):
    saved = draft(pathologist, mine, ids, "Original.")
    request.getfixturevalue("later_stage")  # the case is signed out (a later stage) meanwhile
    client.force_login(pathologist)
    response = post_diagnosis(
        client, url("diagnosis-edit", mine, saved), posted(ids, 1, text="Zzlate.")
    )
    body = response.content.decode()
    assert response.status_code == 200 and "Zzlate." in body
    assert "past review" in body and "Save the diagnosis</button>" not in body
    assert Diagnosis.objects.get().revision == 1


def test_a_pathologist_who_lost_the_role_meanwhile_keeps_the_typing_with_nothing_to_save(
    client, pathologist, mine, ids
):
    saved = draft(pathologist, mine, ids, "Original.")
    pathologist.groups.set([Group.objects.get(name="supervisor")])
    client.force_login(pathologist)
    response = post_diagnosis(
        client, url("diagnosis-edit", mine, saved), posted(ids, 1, text="Zzlate.")
    )
    body = response.content.decode()
    assert response.status_code == 200 and "Zzlate." in body
    assert "holds the Pathologist role" in body and "Save the diagnosis</button>" not in body
    assert Diagnosis.objects.get().revision == 1


def test_a_reassigned_edit_names_the_new_pathologist_from_the_redraw(
    client, supervisor, pathologist, pathologist_two, mine, ids
):
    saved = draft(pathologist, mine, ids, "Original.")
    client.force_login(pathologist)
    current = mine.assignments.get(replaced_by__isnull=True)
    assign_case(
        actor=supervisor,
        case_id=mine.pk,
        pathologist=pathologist_two.pk,
        seen=current.pk,
        reason="Example handover.",
    )
    response = post_diagnosis(
        client, url("diagnosis-edit", mine, saved), posted(ids, 1, text="Zzlate.")
    )
    errors = " ".join(response.context["form"].non_field_errors())
    assert f"assigned to {pathologist_label(pathologist_two)} now" in errors
    assert errors.count("only the case's pathologist") == 1
    assert DiagnosisRevision.objects.count() == 1


# --- D10: Remove asks first and names its draft ---------------------------------------------------


def test_remove_and_change_name_their_draft_and_remove_posts_only_from_its_dialog(
    client, pathologist, mine, ids
):
    saved = draft(pathologist, mine, ids, "Both parts.")
    client.force_login(pathologist)
    root = page(client.get(url("case", mine)))
    names = {
        text_of(node).strip()
        for node in elements(root)
        if node.name in {"a", "button"} and text_of(node).strip().startswith(("Change", "Remove"))
    }
    assert "Change the diagnosis of parts A, B" in names
    assert "Remove the diagnosis of parts A, B" in names
    forms = [
        node
        for node in elements(root)
        if node.name == "form"
        and dict(node.attributes).get("action") == url("diagnosis-remove", mine, saved)
    ]
    assert len(forms) == 1
    (dialog,) = [
        node
        for node in elements(root)
        if dict(node.attributes).get("id") == f"remove-diagnosis-{saved.pk}"
    ]
    assert forms[0] in list(elements(dialog))
    hidden = [n for n in elements(forms[0]) if dict(n.attributes).get("name") == "revision"]
    assert [dict(node.attributes)["value"] for node in hidden] == ["1"]


# --- D12: a line break counts once ----------------------------------------------------------------


@pytest.mark.parametrize(("field", "limit"), [("text", 4000), ("microscopic", 10000)])
def test_one_character_over_the_limit_with_line_breaks_is_refused(
    client, pathologist, mine, ids, field, limit
):
    client.force_login(pathologist)
    typed = ("x" * (limit - 2) + "\ny!").replace("\n", "\r\n")  # one over, counting LF once
    assert len(typed.replace("\r\n", "\n")) == limit + 1
    response = post_diagnosis(client, url("diagnosis-new", mine), posted(ids, 0, **{field: typed}))
    assert response.status_code == 200 and field in response.context["form"].errors
    assert not Diagnosis.objects.exists()


def test_a_lone_carriage_return_is_one_line_break(client, pathologist, mine, ids):
    client.force_login(pathologist)
    response = post_diagnosis(
        client, url("diagnosis-new", mine), posted(ids, 0, text="First\rSecond")
    )
    assert response.status_code == 302
    assert Diagnosis.objects.get().text == "First\nSecond"


# --- D13: both editors open in the shared dialog --------------------------------------------------


def test_a_refused_save_in_the_dialog_answers_the_dialog_with_the_typing(
    client, pathologist, mine, ids
):
    saved = draft(pathologist, mine, ids, "Original.")
    client.force_login(pathologist)
    response = post_diagnosis(
        client,
        url("diagnosis-edit", mine, saved),
        posted(ids, 1, text=""),
        headers={"X-VR-Form": "1"},
    )
    assert response.status_code == 200 and response.context["form_dialog"]
    assert "<html" not in response.content.decode()
    saved_now = post_diagnosis(
        client,
        url("diagnosis-edit", mine, saved),
        posted(ids, 1, text="Zznew."),
        headers={"X-VR-Form": "1"},
    )
    assert saved_now.status_code == 204 and saved_now["HX-Redirect"] == url("case", mine)


# --- D14: at most three secondary header actions --------------------------------------------------


def header(response):
    return next(
        node
        for node in elements(page(response))
        if "vr-page-actions" in dict(node.attributes).get("class", "").split()
    )


def primary_link(actions):
    primaries = [
        node
        for node in elements(actions)
        if "btn-primary" in dict(node.attributes).get("class", "").split()
    ]
    if not primaries:
        return None
    (primary,) = primaries
    assert primary.name == "a"
    assert [node for node in actions.children if not isinstance(node, str)][-1] is primary
    return text_of(primary), dict(primary.attributes)["href"]


def more_links(actions):
    menus = [
        node
        for node in elements(actions)
        if "dropdown" in dict(node.attributes).get("class", "").split()
    ]
    if not menus:
        return None
    (menu,) = menus
    assert menu in actions.children
    return [
        (text_of(node), dict(node.attributes)["href"])
        for node in elements(menu)
        if node.name == "a"
    ]


def test_a_dual_role_header_moves_the_extra_actions_to_more_and_keeps_the_primary_last(
    client, make_user, pathologist, ready_case
):
    actor = make_user("covering-supervisor-n", "supervisor", "pathologist")
    assign_case(actor=actor, case_id=ready_case.pk, pathologist=actor, seen=None)
    client.force_login(actor)
    actions = header(client.get(url("case", ready_case)))
    children = [node for node in actions.children if not isinstance(node, str)]
    shown = [text_of(node).strip() for node in children if node.name == "a"]
    assert shown == ["Reassign", "Preview the report", "Case", "Add a diagnosis"]
    assert more_links(actions) == [
        ("Slides", reverse("histology:slides", args=[ready_case.pk])),
        ("Call log", reverse("reports:call_log", args=[ready_case.pk])),
    ]
    assert "btn-primary" in dict(children[-1].attributes)["class"]
    assert primary_link(actions) == ("Add a diagnosis", url("diagnosis-new", ready_case))


@pytest.mark.parametrize(
    "role", ["supervisor", "pathologist", "pathologists_assistant", "client_services", "billing"]
)
def test_a_single_role_header_uses_more_only_for_a_fourth_secondary_action(
    client, make_user, supervisor, pathologist, ready_case, role
):
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist, seen=None)
    client.force_login(pathologist if role == "pathologist" else make_user(f"one-{role}", role))
    actions = header(client.get(url("case", ready_case)))
    secondaries = [
        node
        for node in actions.children
        if not isinstance(node, str)
        and "btn-outline-secondary" in dict(node.attributes).get("class", "").split()
    ]
    case = ("Case", reverse("cases:detail", args=[ready_case.pk]))
    slides = ("Slides", reverse("histology:slides", args=[ready_case.pk]))
    preview = ("Preview the report", url("preview", ready_case))
    log = ("Call log", reverse("reports:call_log", args=[ready_case.pk]))
    draft = ("Add a diagnosis", url("diagnosis-new", ready_case))
    reassign = ("Reassign", url("assign", ready_case))
    expected, more, primary = {
        "supervisor": ([preview, case, slides], [log], reassign),
        "pathologist": ([preview, case, slides], [log], draft),
        "pathologists_assistant": ([preview, case, slides], None, reassign),
        "client_services": ([case, slides, log], None, None),
        "billing": ([case, slides], None, None),
    }[role]
    assert [(text_of(node), dict(node.attributes)["href"]) for node in secondaries] == expected
    assert more_links(actions) == more
    assert primary_link(actions) == primary
