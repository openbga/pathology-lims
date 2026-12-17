"""The print and protected content views of a signed addendum. All data is invented."""

import subprocess
from datetime import UTC, datetime
from xml.etree import ElementTree

import pytest
from django.template.loader import render_to_string
from django.utils.html import escape, strip_tags

from reports import render
from reports.content import local_instant
from reports.tests.conftest import poppler_program
from reports.tests.test_render import content

UNSUPPORTED = "\ue000"


def addendum_document(
    target, *, sequence=2, text="Additional sections examined.", results="Further levels reviewed."
):
    """A signed document in the storage format, independent of the release writer."""
    original = (
        target["addition"]["original"]
        if target["version"]["kind"] == "addendum"
        else {"version": target["version"], "signature": target["signature"]}
    )
    return {
        **target,
        "version": {
            "number": f"{target['case']['number']}-R{sequence}",
            "sequence": sequence,
            "kind": "addendum",
        },
        "addition": {
            "target": target["version"]["number"],
            "original": original,
            "text": text,
            "results": results,
            "changes": ["Addendum text", "Further-work results"] if results else ["Addendum text"],
        },
        "signature": {
            "meaning": "Addendum signed",
            "signer": {"id": sequence + 7, "name": f"Example Signer {sequence}"},
            "signed_at": local_instant(datetime(2026, 4, sequence, 13, 15, tzinfo=UTC)),
        },
    }


def render_page(document):
    return render_to_string(
        "reports/_document.html", {"doc": render.presentation(document), "revealed": True}
    )


@pytest.mark.parametrize("html", [render.render_html, render_page])
def test_a_chained_addendum_shows_its_target_and_attributes_the_unchanged_original(html, settings):
    settings.TIME_ZONE = "America/New_York"
    original = content(text="Unchanged original diagnosis.")
    second = addendum_document(original, text="Earlier addendum text.")
    settings.TIME_ZONE = "Asia/Kolkata"
    third = addendum_document(second, sequence=3, text="Current addendum text.")
    settings.TIME_ZONE = "Pacific/Auckland"
    shown = " ".join(strip_tags(html(third)).split())
    expected = (
        "Addendum to S26-000123-R2",
        "Current addendum text.",
        "Further levels reviewed.",
        "Addendum signed",
        "Example Signer 3",
        "2026-04-03 18:45 (UTC+05:30)",
        "Original report S26-000123-R1",
        "The original findings remain current.",
    )
    positions = [shown.index(part) for part in expected]
    assert positions == sorted(positions)
    for value in (
        "Avery Example",
        "2026-03-09 11:30 (UTC-04:00)",
        "Unchanged original diagnosis.",
        "Enlarging lesion.",
        "Example Pathology Laboratory",
        "Example Dermatology Clinic",
        "Rowan Examplar, MD",
        "Medical record number: ZZ-77",
    ):
        assert value in shown
    assert "Earlier addendum text." not in shown
    assert "Example Signer 2" not in shown


@pytest.mark.parametrize("html", [render.render_html, render_page])
def test_addendum_text_is_escaped_and_empty_results_are_omitted(html):
    markup = '<img src="https://example.invalid/escaped.png">'
    shown = html(addendum_document(content(), text=markup, results=""))
    assert markup not in shown
    assert escape(markup) in shown
    assert "Further-work results" not in shown


def test_addendum_kind_requires_addition_content():
    source = content()
    source["version"]["kind"] = "addendum"
    with pytest.raises(KeyError, match="addition"):
        render.render_html(source)


@pytest.mark.parametrize(
    ("path", "field"),
    [
        (("version", "number"), "the addendum number"),
        (("addition", "target"), "the supplemented report number"),
        (("addition", "text"), "the addendum text"),
        (("addition", "results"), "the further-work results"),
        (("signature", "meaning"), "the addendum signature meaning"),
        (("signature", "signer", "name"), "the addendum signer's name"),
        (("addition", "original", "version", "number"), "the original report number"),
        (("addition", "original", "signature", "signer", "name"), "the original signer's name"),
    ],
)
def test_addendum_refuses_every_new_unprintable_value_by_field(path, field, monkeypatch):
    def never(html):
        pytest.fail("The unprintable document was sent to the renderer.")

    monkeypatch.setattr(render, "render_document", never)
    source = addendum_document(content())
    place = source
    for key in path[:-1]:
        place = place[key]
    place[path[-1]] = UNSUPPORTED
    assert UNSUPPORTED in render.render_html(source)

    with pytest.raises(render.Unprintable) as refused:
        render.render_pdf(source)
    assert refused.value.fields == (field,)
    assert UNSUPPORTED not in str(refused.value)


def test_addendum_pdf_keeps_reviewed_spaces_and_tabs(renderer):
    source = addendum_document(
        content(),
        text="A TextValue\nA  TextValue\nA      TextValue\nA\tTextValue",
        results="A WorkValue\nA  WorkValue\nA      WorkValue\nA\tWorkValue",
    )
    data = render.render_pdf(source)
    xml = ElementTree.fromstring(
        subprocess.check_output([poppler_program("pdftotext"), "-bbox", "-", "-"], input=data)
    )
    words = xml.find(".//{*}page").findall(".//{*}word")

    for marker in ("TextValue", "WorkValue"):
        rows = sorted(
            (word for word in words if word.text == marker),
            key=lambda word: float(word.get("yMin")),
        )
        single_space, double_space, six_spaces, tab = [float(word.get("xMin")) for word in rows]
        space_width = double_space - single_space
        assert space_width > 0
        assert six_spaces - single_space == pytest.approx(5 * space_width, abs=0.25)
        assert tab > double_space


def test_the_long_addendum_prints_composed_unicode_and_identifies_each_page(renderer):
    source = addendum_document(
        content(demonstration=True),
        text="E\u0301chantillon sec.\n" * 550 + "End of addendum text.",
        results="Z" * 9_950 + "\nEnd of further-work results.",
    )
    data = render.render_pdf(source)
    text = subprocess.check_output(
        [poppler_program("pdftotext"), "-layout", "-", "-"], input=data
    ).decode()
    pages = text.rstrip("\f").split("\f")

    assert len(pages) >= 4
    for index, page in enumerate(pages, start=1):
        assert "Example Pathology Laboratory" in page
        assert "Case S26-000123 (demonstration) · Report S26-000123-R2" in page
        assert f"Page {index} of {len(pages)}" in page
    assert "Addendum to S26-000123-R1" in pages[0]
    assert text.count("Échantillon sec.") == 550
    assert sum(len(word) for word in text.split() if not word.strip("Z")) == 9_950
    assert "End of addendum text." in text
    assert "End of further-work results." in text
    assert "Addendum signed by Example Signer 2" in text
    assert any("Original report S26-000123-R1" in page and "Diagnosis" in page for page in pages)
    assert "Signed out by Avery Example" in pages[-1]
    assert "End of report S26-000123-R2" in pages[-1]
