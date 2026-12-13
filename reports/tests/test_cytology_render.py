"""The same frozen cytology projection for staff and print, with invented content."""

import pytest
from django.template.loader import render_to_string
from django.utils.html import escape

from reports import content, render
from reports.amendment_fields import correction
from reports.tests.test_addendum_document import UNSUPPORTED, render_page
from reports.tests.test_amendment_document import CATEGORY, sign
from reports.tests.test_call_log_document import AFTER, issues, section
from reports.tests.test_marker_documents import text_of
from reports.tests.test_render import content as original


def document():
    first = original(diagnoses=2)
    first["parts"][0]["gross"] = ""
    first["parts"][1]["gross"] = ""
    first["cytology"] = {
        "format": "pl.cytology/1",
        "review": {
            "version": first["version"]["number"],
            "signer": first["signature"]["signer"].copy(),
            "signed_at": first["signature"]["signed_at"],
        },
        "parts": [
            {
                "designator": "A",
                "adequacy": "First synthetic assessment.",
                "preparations": [
                    {"code": "A-1", "kind": "Smear", "slides": []},
                    {"code": "A1", "kind": "Cell block", "slides": ["A1-1", "A1-3"]},
                ],
            },
            {
                "designator": "B",
                "adequacy": "Second synthetic assessment.",
                "preparations": [{"code": "B-1", "kind": "Touch preparation", "slides": []}],
            },
        ],
    }
    return first


def proposal(source, **updates):
    corrected, _, changes = correction(source, updates)
    return content.amendment(
        source,
        source=source,
        sequence=source["version"]["sequence"] + 1,
        corrected=corrected,
        changes=changes,
        category=CATEGORY,
        reason="Correct the example wording.",
    )


@pytest.mark.parametrize("html", [render_page, render.render_html])
def test_only_the_cytology_route_omits_empty_gross_descriptions(html):
    for previous in issues(AFTER):
        previous["parts"][0]["gross"] = ""
        shown = text_of(html(previous))
        assert "Gross description A. Skin, site 1 (Left) Not recorded" in shown
        assert "Cytology preparations" not in shown
        assert "cytology" not in " ".join(label for label, _ in render.printed_fields(previous))

    current = document()
    current["call_log"] = section(AFTER)
    shown = text_of(html(current))
    assert "Gross description" not in shown
    assert shown.index("Call log") < shown.index("Microscopic description")
    assert shown.index("Microscopic description") < shown.index("Cytology preparations")
    current["parts"][1]["gross"] = "Recorded description."
    shown = text_of(html(current))
    assert "Gross description B. Skin, site 2 Recorded description. Clinical history" in shown


def test_incomplete_sign_preview_does_not_imply_a_review_or_demand_grossing():
    body = original()
    del body["signature"]
    body["parts"][0]["gross"] = ""
    shown = render_to_string(
        "reports/_document.html",
        {"doc": render.presentation(content.withheld(body), cytology_workflow=True)},
    )
    assert "Gross description" not in shown and "Cytology preparations" not in shown


@pytest.mark.parametrize("html", [render_page, render.render_html])
def test_the_display_escapes_the_frozen_values_and_omits_internal_details(html, settings):
    settings.TIME_ZONE = "Asia/Kathmandu"
    body = document()
    settings.TIME_ZONE = "America/New_York"
    markup = '<img src="https://example.invalid/image">\nA  B\tC'
    private = "Private synthetic detail"
    section = body["cytology"]
    section["review"]["signer"].update(id=945173, name=markup)
    part = section["parts"][0]
    part.update(adequacy=markup, notes=private, volume=private)
    part["preparations"][1].update(content_note=private, kind=markup)
    before = content.canonical(body)
    shown = html(body)
    assert markup not in shown and shown.count(escape(markup)) == 3
    assert 'datetime="2026-03-09T21:15:00.000+05:45"' in shown
    assert 'data-vr-exact-instant="2026-03-09T21:15:00.000000+05:45"' in shown
    assert "Reviewed at 2026-03-09 21:15 (UTC+05:45)" in text_of(shown)
    for secret in (private, "945173"):
        assert secret not in str((render.presentation(body), render.printed_fields(body), shown))
    assert content.canonical(body) == before


def test_a_new_unsigned_correction_does_not_credit_the_previous_corrector():
    first = document()
    second = sign(proposal(first, **{"adequacy:A": "Second example.", "adequacy:B": "Also new."}))
    draft = proposal(second, **{"adequacy:A": "Third example.\nTwo lines."})
    shown = text_of(render_page(draft))
    assert "Original review Report version S26-000123-R1 Reviewed by Avery Example" in shown
    assert "Adequacy Third example. Two lines. B. Skin, site 2" in shown
    assert "Adequacy Also new. Corrected in S26-000123-R2 Corrected by Example Signer 2" in shown
    assert shown.count("Corrected by") == 1


@pytest.mark.parametrize(
    ("path", "label"),
    [
        (("review", "version"), "the original cytology report number"),
        (("review", "signer", "name"), "the cytology reviewer's name"),
        (("parts", 0, "designator"), "the cytology part"),
        (("parts", 0, "preparations", 0, "code"), "the preparation code"),
        (("parts", 0, "preparations", 1, "kind"), "the preparation kind"),
        (("parts", 0, "preparations", 1, "slides", 1), "the checked slides"),
        (("parts", 0, "adequacy"), "part A's adequacy"),
        (("parts", 0, "corrected_in"), "the correcting report number"),
        (("parts", 0, "recorder"), "the adequacy corrector's name"),
    ],
)
def test_unprintable_cytology_values_are_refused_by_field_without_echoing(monkeypatch, path, label):
    def never(html):
        pytest.fail("An unsupported character reached the renderer.")

    monkeypatch.setattr(render, "render_document", never)
    body = sign(proposal(document(), **{"adequacy:A": "Updated example."}))
    field = body["cytology"]
    for key in path[:-1]:
        field = field[key]
    field[path[-1]] = f"Private {UNSUPPORTED} example"
    with pytest.raises(render.Unprintable) as refused:
        render.render_pdf(body)
    assert refused.value.fields == (label,)
    assert "Private" not in str(refused.value)
