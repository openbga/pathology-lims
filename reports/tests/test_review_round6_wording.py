"""Unicode spelling, the Sign out help and distinct letters from the original Linux regression.

Review round 6, the reviewer's module adopted (SO21): what the help promises."""

import json
import subprocess
import unicodedata

import pytest
from django.conf import settings
from fontTools import unicodedata as font_unicode

from core.pdf import printable
from reports.render import Unprintable, render_pdf
from reports.tests.conftest import poppler_program
from reports.tests.test_render import content


def extracted(pdf, mode):
    return subprocess.check_output(
        [poppler_program("pdftotext"), mode, "-", "-"], input=pdf
    ).decode()


def short_report(family, given):
    doc = content(family_name=family, given_names=given)
    doc["diagnoses"][0]["microscopic"] = ""
    return doc


def instructions():
    page = json.loads((settings.BASE_DIR / "docs/pages/reports/sign.json").read_text())
    description = next(
        item["description"]
        for section in page["sections"]
        for item in section["items"]
        if item["label"] == "Scripts the report prints"
    )
    workflow = (settings.BASE_DIR / "docs/workflows.md").read_text()
    note = (settings.BASE_DIR / "changelog.d/2026-12-10-sign-out-and-report.md").read_text()
    published = (settings.BASE_DIR / "CHANGELOG.md").read_text()
    return [" ".join(text.split()) for text in (description, workflow, note, published)]


@pytest.mark.parametrize(
    ("source", "canonical", "permitted"),
    [
        ("\u1fef", "\u0060", False),  # Greek varia, canonically grave accent
        ("\u1ffd", "\u00b4", False),  # Greek oxia, canonically acute accent
        ("\u1fee", "\u0385", True),  # Greek dialytika and oxia, canonically dialytika tonos
    ],
)
def test_standalone_greek_accents_and_their_canonical_spellings_agree(
    renderer, source, canonical, permitted
):
    assert source != canonical and unicodedata.normalize("NFC", source) == canonical
    if permitted:
        doc = short_report(f"First[{source}]", f"Other[{canonical}]")
        issued = render_pdf(doc)
        for mode in ("-layout", "-raw"):
            text = extracted(issued, mode)
            assert f"First[{canonical}]" in text and f"Other[{canonical}]" in text
        assert doc["patient"]["family_name"] == f"First[{source}]"
    else:
        for spelling in (source, canonical):
            with pytest.raises(Unprintable) as refused:
                render_pdf(short_report("Invented", spelling))
            assert refused.value.fields == ("the patient's name",)


@pytest.mark.parametrize(
    ("typed", "single"),
    [("b\u0307", "ḃ"), ("p\u0307", "ṗ"), ("M\u0307", "Ṁ"), ("K\u0301", "Ḱ")],
)
def test_a_single_composed_character_must_also_be_on_the_printable_list(typed, single):
    assert unicodedata.normalize("NFC", typed) == single and len(single) == 1
    assert ord(single) not in printable()
    for spelling in (typed, single):
        with pytest.raises(Unprintable) as refused:
            render_pdf(short_report("Invented", spelling))
        assert refused.value.fields == ("the patient's name",)


def test_operator_instructions_qualify_the_single_character_condition():
    # Irish lenited b, ḃ, is a single Latin character. Signing refuses either spelling.
    for description in instructions():
        assert "prints when the two form a single character, such as" not in description, (
            "Forming one character does not guarantee that the letter is in the supported set"
        )


def test_operator_instructions_do_not_promise_all_other_spacing_accents_print():
    # Modifier letter acute and grave are distinct from U+00B4 and ASCII grave in the help.
    for other in ("ˊ", "ˋ"):
        assert unicodedata.normalize("NFC", other) == other
        with pytest.raises(Unprintable) as refused:
            render_pdf(short_report("Invented", other))
        assert refused.value.fields == ("the patient's name",)
    for description in instructions():
        assert "the others, such as" not in description, (
            "The refused standalone accent list is not exhaustive"
        )


def test_only_the_named_scripts_and_common_characters_remain_after_nfc():
    assert {font_unicode.script(chr(point)) for point in printable()} == {
        "Latn",
        "Grek",
        "Cyrl",
        "Zyyy",
    }
    for unsupported in ("森", "한", "א", "أ", "ཚ", "𝔸"):
        with pytest.raises(Unprintable) as refused:
            render_pdf(short_report("Invented", unsupported))
        assert refused.value.fields == ("the patient's name",)
    # This is canonical composition. Compatibility decomposition of mathematical A into A
    # cannot make an otherwise unsupported character printable.
    assert unicodedata.normalize("NFKC", "𝔸") == "A"
    assert unicodedata.normalize("NFC", "𝔸") == "𝔸"


def test_original_linux_letters_stay_distinct_from_their_previous_substitutions(renderer):
    # The former Latin Extended subset problem drew Ħ and ə with the Latin glyphs b and ×.
    # Both discriminating letters are legal without the former sample's now-unsupported acute.
    source = short_report("Original[Ħəlena]", "Control[b×lena]")
    issued = render_pdf(source)
    for mode in ("-raw", "-layout"):
        text = extracted(issued, mode)
        assert "Original[Ħəlena]" in text
        assert "Control[b×lena]" in text
    with pytest.raises(Unprintable) as refused:
        render_pdf(short_report("Ħə\u0301lena", "Invented"))
    assert refused.value.fields == ("the patient's name",)
