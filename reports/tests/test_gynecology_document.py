"""Synthetic primary findings in masked previews, frozen originals and later issues."""

import json
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from django.db.models import JSONField, Value
from django.template.loader import render_to_string
from django.utils.html import escape

from cases.models import Case
from reports import content, gynecology, render
from reports.tests.test_addendum_document import UNSUPPORTED, render_page
from reports.tests.test_amendment_document import amended, poppler, sign
from reports.tests.test_call_log_document import AFTER
from reports.tests.test_call_log_document import section as call_log
from reports.tests.test_marker_documents import text_of
from reports.tests.test_render import content as original
from signout.previous_cases import _OnlyDiagnoses

PRIVATE = "Private example history."
RESULT = "Synthetic result."
REVISED = "Revised example result."


def revision(pk, wording, *, direct=False):
    return SimpleNamespace(
        choice_id=pk + 400,
        pk=pk,
        sequence=2,
        code=f"PRIVATE-{pk}",
        wording=wording,
        is_negative=direct,
        allow_release=direct,
        reason=PRIVATE,
    )


def section(route, *, result=None):
    screen = SimpleNamespace(
        pk=900231,
        recorder="Example Reader",
        recorded_by_id=768231,
        recorded_at=datetime(2026, 3, 9, 14, 30, 0, 123456, tzinfo=UTC),
        history=SimpleNamespace(
            preparations={"13": "smear", "12": "liquid_based"}, treatment=PRIVATE
        ),
        interpretation_id=41,
        adequacies={"13": 42, "12": 43},
        reason=PRIVATE,
    )
    revisions = {
        41: result or revision(41, RESULT, direct=route == "direct"),
        42: revision(42, "First assessment."),
        43: revision(43, "Second assessment."),
    }
    slides = [
        SimpleNamespace(
            part_id=part,
            part_revision=2,
            part__designator=letter,
            slide_id=pk,
            number=number,
            revision=3,
        )
        for part, letter, pk, number in [(13, "A", 121, 1), (13, "A", 125, 3), (12, "B", 123, 2)]
    ]
    return gynecology._section(screen, route, revisions, slides, screen.interpretation_id)


def preview(route="confirmation"):
    body = original(diagnoses=3)
    del body["signature"]
    for part in body["parts"]:
        part["gross"] = ""
    body["parts"][-1].update(
        rejected=True,
        dispositions=[
            {
                "outcome": "Rejected",
                "condition": "Example issue.",
                "disposition": "Example decision.",
            }
        ],
    )
    body["gynecology"] = section(route)
    body["diagnoses"] = gynecology.diagnoses(body["gynecology"])
    return body


def release(body):
    direct = body["gynecology"]["route"] == "direct"
    return content.signed(
        body,
        signer_id=768231 if direct else 865321,
        signer_name="Example Reader" if direct else "Example Supervisor",
        signed_at=datetime(2026, 3, 9, 15, 30, tzinfo=UTC),
    )


def check(document):
    gynecology.check_document(document, SimpleNamespace(**document["version"]), workflow=True)


@pytest.mark.django_db
def test_build_uses_one_findings_group_and_only_selected_revisions(drafted):
    ordinary = content.build(drafted.pk)
    selected = revision(41, RESULT)
    body = content.build(drafted.pk, gynecology=section("confirmation", result=selected))
    selected.wording = "A later edit."
    assert "gynecology" not in ordinary and len(ordinary["diagnoses"]) == 2
    assert "cytology" not in body
    assert {k: v for k, v in body.items() if k not in {"gynecology", "diagnoses"}} == {
        k: v for k, v in ordinary.items() if k != "diagnoses"
    }
    assert body["diagnoses"] == [
        {"parts": ["A", "B"], "diagnosis": RESULT, "microscopic": "", "comment": ""}
    ]
    assert body["gynecology"]["interpretation"]["wording"] == RESULT
    assert PRIVATE not in content.canonical(body)
    findings = (
        Case.objects.filter(pk=drafted.pk)
        .annotate(findings=_OnlyDiagnoses(Value(body, output_field=JSONField())))
        .values_list("findings", flat=True)
        .get()
    )
    assert findings == [[["A", "B"], RESULT]]


@pytest.mark.parametrize("route", ["direct", "confirmation"])
def test_reviewed_state_and_frozen_release_are_the_same_document(route, settings, renderer):
    settings.TIME_ZONE = "Asia/Kathmandu"
    body = preview(route)
    body["call_log"] = call_log(AFTER)
    claim = content.seen_claim(body)
    masked = render_to_string(
        "reports/_document.html", {"doc": render.presentation(content.withheld(body))}
    )
    assert "Original release" not in masked and "Confirmed by" not in masked
    assert "Screened by" in masked and "Example Reader" in masked
    assert all(value not in masked for value in ("Zzrenderfamily", "Qqrendergiven", "ZZ-77"))
    signed = release(body)
    check(signed)
    assert "review" not in body["gynecology"]
    assert content.seen_claim(signed) == claim
    settings.TIME_ZONE = "Europe/London"
    fields = [text for _, text in render.printed_fields(signed)]
    pdf = " ".join(poppler(render.render_pdf(signed), "-layout").decode().split())
    for text in (text_of(render_page(signed)), pdf):
        assert text.count(RESULT) == 1 and text.count("First assessment.") == 1
        assert "Preparation Conventional Checked slides A-1, A-3 Adequacy First assessment." in text
        assert "Preparation Liquid-based Checked slides B-2 Adequacy Second assessment." in text
        assert "Screened by Example Reader Screened at 2026-03-09 20:15 (UTC+05:45)" in text
        assert "Signed at 2026-03-09 21:15 (UTC+05:45)" in text
        assert "Example decision." in text and "Gross description" not in text
        assert "Confirmed by Example Reader" not in text
        assert text.index(RESULT) < text.index("Call log")
        if route == "direct":
            assert "Released by Example Reader" in text and "Confirmed by" not in text
        else:
            assert "Confirmed by Example Supervisor" in text and "Released by" not in text
    assert fields.count(RESULT) == 1
    assert "A-1, A-3" in fields and "Example Reader" in fields
    for private in (PRIVATE, "PRIVATE-", "900231", "768231", "865321"):
        assert private not in str((masked, render.presentation(signed), fields, pdf))
    for path, changed in [
        (("route",), "other"),
        (("screen_id",), 8),
        (("screener", "id"), 9),
        (("interpretation", "sequence"), 1),
        (("parts", 0, "slides", 0, "revision"), 4),
        (("parts", 1, "adequacy", "wording"), "Changed"),
    ]:
        altered = deepcopy(signed)
        owner = altered["gynecology"]
        for key in path[:-1]:
            owner = owner[key]
        owner[path[-1]] = changed
        assert content.seen_claim(altered) != claim


def test_corrections_and_addenda_keep_each_review_attributed_and_paginate_long_text(renderer):
    first = release(preview("direct"))
    before = content.canonical(first)
    corrected = deepcopy(content.shared_fields(first))
    changed = corrected["gynecology"]
    changed["interpretation"] = gynecology.choice(revision(59, REVISED))
    corrected["diagnoses"] = gynecology.diagnoses(changed)
    second = amended(first, first, 2, corrected, ["Interpretation"], "Example amendment.")
    next_change = deepcopy(content.shared_fields(second))
    line = "Δ example"
    token = "Ж" * 750
    wording = "\n".join([*[line] * 85, token, "End of example."])
    next_change["gynecology"]["parts"][0]["adequacy"] = gynecology.choice(revision(60, wording))
    third = amended(second, second, 3, next_change, ["Adequacy (A)"], "Another amendment.")
    addition = content.addendum(third, sequence=4, text="An extra finding.")
    issue = sign(addition)
    for document in (first, second, third, issue):
        check(document)
        assert document["gynecology"]["review"] == first["gynecology"]["review"]
    assert content.canonical(first) == before
    assert issue["diagnoses"][0]["diagnosis"] == REVISED
    assert issue["gynecology"] == third["gynecology"]
    altered = deepcopy(addition)
    altered["gynecology"]["review"]["signer"]["name"] = "Changed"
    assert content.seen_claim(altered) != content.seen_claim(addition)
    for document in (third, issue):
        pages = poppler(render.render_pdf(document), "-layout").decode().rstrip("\f").split("\f")
        assert len(pages) >= 3
        for text in (text_of(render_page(document)), " ".join(" ".join(pages).split())):
            assert text.count(REVISED) == 1 and RESULT not in text
            assert "Corrected in S26-000123-R2 Corrected by Example Signer 2" in text
            assert "Corrected in S26-000123-R3 Corrected by Example Signer 3" in text
            assert "Released by Example Reader" in text and "Confirmed by" not in text
            assert text.count(line) == 85 and text.count("Ж") == len(token)
            assert text.index("End of example.") < text.index("Corrected by Example Signer 3")


@pytest.mark.parametrize("html", [render_page, render.render_html])
def test_escaping_and_the_printability_check_exclude_nonprinting_details(html):
    doc = release(preview())
    markup = '<img src="https://example.invalid/test">'
    doc["gynecology"]["parts"][0]["adequacy"]["wording"] = markup
    assert escape(markup) in html(doc) and markup not in html(doc)
    doc["gynecology"]["screener"]["name"] = PRIVATE + UNSUPPORTED
    with pytest.raises(render.Unprintable) as refused:
        render.render_pdf(doc)
    assert refused.value.fields == ("the screener's name",)
    assert PRIVATE not in str(refused.value)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("screen_id",), 1.0),
        (("interpretation", "is_negative"), 1),
        (("parts", 1, "adequacy", "revision_id"), True),
        (("parts", 1, "slides", 0, "slide_id"), 121),
        (("parts", 0, "slides", 1, "code"), "A-9"),
        (("review", "signer", "name"), "A different signer"),
        (("screener", "id"), 865321),
        (("route",), "direct"),
        (("screened_at",), "2026-03-09T23:30:00.000000+00:00"),
        (("reason",), PRIVATE),
    ],
)
def test_damaged_or_mismatched_release_cannot_become_a_new_source(path, value):
    doc = json.loads(content.canonical(release(preview())))
    owner = doc["gynecology"]
    for key in path[:-1]:
        owner = owner[key]
    owner[path[-1]] = value
    with pytest.raises(ValueError):
        check(doc)


def test_workflow_and_prior_finding_must_match():
    doc = release(preview())
    with pytest.raises(ValueError):
        gynecology.check_document(doc, None, workflow=False)
    with pytest.raises(ValueError):
        gynecology.check_document(original(), None, workflow=True)
    doc["diagnoses"][0]["parts"].append("C")
    with pytest.raises(ValueError):
        check(doc)
