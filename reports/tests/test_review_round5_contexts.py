"""Single- and multi-field samples using the production report template and both Poppler readers.

Review round 5, the reviewer's module adopted (SO20, SO21): a letter is one character, so a
letter and an accent left over once composed are refused, naming the field."""

import re
import subprocess
import unicodedata as ud

import pytest

from core.pdf import ACCEPTED, UnprintableText
from reports.render import render_pdf
from reports.tests.conftest import poppler_program
from reports.tests.test_render import content


def extract(document, mode):
    return subprocess.check_output(
        [poppler_program("pdftotext"), mode, "-", "-"], input=document
    ).decode()


def tagged(text, key):
    return ["".join(v.split()) for v in re.findall(key + r"\[([^\]]*)\]", text)]


def short_document():
    doc = content(text="Synthetic cells.")
    doc["diagnoses"][0]["microscopic"] = ""
    return doc


@pytest.mark.parametrize("mode", ["-layout", "-raw"])
def test_ordinary_compositions_are_exact_in_one_narrative_and_across_report_fields(renderer, mode):
    a = "α\u0313\u0301\u0345"
    b = "e\u0323\u0302"
    c = "µμΩΩÅÅ"
    assert [ud.normalize("NFC", s) for s in (a, b, c)] == ["ᾄ", "ệ", "µμΩΩÅÅ"]
    doc = short_document()
    doc["diagnoses"][0]["diagnosis"] = f"Greek[{a}/{ud.normalize('NFC', a)}] Viet[{b}/ệ]"
    doc["case"]["clinical_history"] = f"Units[{c}] Greek[{a}/ᾄ]"
    doc["laboratory"]["name"] = f"Lab[{b}/ệ]"
    doc["signature"]["signer"]["name"] = f"Signer[{b}/ệ]"
    output = extract(render_pdf(doc), mode)
    for marker, expected, count in [
        ("Greek", "ᾄ/ᾄ", 2),
        ("Viet", "ệ/ệ", 1),
        ("Units", "µμΩΩÅÅ", 1),
        ("Lab", "ệ/ệ", 2),
        ("Signer", "ệ/ệ", 1),
    ]:
        assert tagged(output, marker) == [expected] * count


@pytest.mark.parametrize("placement", ["one-narrative", "separate-fields"])
@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("mark", ["", "\u0323"], ids=["letters", "letters-with-dot-below"])
def test_a_later_word_keeps_its_own_letter_in_each_location(renderer, placement, swap, mark):
    first, second = ("Ἠ" + mark, "Ἀ" + mark)
    if swap:
        first, second = second, first
    doc = short_document()
    doc["diagnoses"][0]["diagnosis"] = f"First[{first}]"
    if placement == "one-narrative":
        doc["diagnoses"][0]["diagnosis"] += f" Second[{second}]"
    else:
        doc["case"]["clinical_history"] = f"Second[{second}]"
    if mark:  # a letter and an accent left over: refused, naming each field that holds one
        with pytest.raises(UnprintableText) as refused:
            render_pdf(doc)
        assert refused.value.fields == (
            ("the diagnosis of part A",)
            if placement == "one-narrative"
            else ("the diagnosis of part A", "the clinical history")
        )
        return
    file = render_pdf(doc)
    readings = {}
    for mode in ("-raw", "-layout"):
        text = extract(file, mode)
        readings[mode] = (tagged(text, "First"), tagged(text, "Second"))
    assert all(pair == ([first], [second]) for pair in readings.values()), readings


@pytest.mark.parametrize(
    "base,marks,composed",
    [
        ("α", "\u0313\u0301\u0345", "ᾄ"),
        ("α", "\u0313\u0301\u0345\u0323", None),  # one accent left over
        ("q", "\u0323\u0300\u0345", None),
        ("ᾄ", "\u0323\u0331", None),
    ],
)
def test_what_composing_leaves_decides(renderer, base, marks, composed):
    typed = base + marks
    doc = short_document()
    doc["diagnoses"][0]["comment"] = "Word[" + typed + "]"
    if composed is None:
        with pytest.raises(UnprintableText) as error:
            render_pdf(doc)
        assert error.value.fields == ("the comment on part A",)
        return
    assert ud.normalize("NFC", typed) == composed
    actual = tagged(extract(render_pdf(doc), "-raw"), "Word")
    assert [ud.normalize("NFC", x) for x in actual] == [composed]


def test_normalization_precedes_character_membership_in_both_directions(renderer):
    assert 0x0344 not in ACCEPTED
    assert ud.normalize("NFC", "ι\u0344") == "ΐ" and ord("ΐ") in ACCEPTED
    doc = short_document()
    doc["case"]["clinical_history"] = "Word[ι\u0344]"
    assert tagged(extract(render_pdf(doc), "-raw"), "Word") == ["ΐ"]
    assert ord("p") in ACCEPTED and 0x0307 not in ACCEPTED  # no combining mark is accepted
    assert ud.normalize("NFC", "p\u0307") == "ṗ" and ord("ṗ") not in ACCEPTED
    doc["case"]["clinical_history"] = "Word[p\u0307]"
    with pytest.raises(UnprintableText) as refused:
        render_pdf(doc)
    assert refused.value.fields == ("the clinical history",)
