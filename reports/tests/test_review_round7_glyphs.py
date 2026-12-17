"""Independent checks of the printing proof using short, unsigned font specimens.

Review round 7, the reviewer's module adopted (SO20): the glyph check reads what the pages paint
and the font programs that paint it."""

import base64
import io
import re
import subprocess
from collections import defaultdict
from xml.etree import ElementTree

import pydyf
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from core import pdf
from reports import proof
from reports.tests.conftest import poppler_program

EXTENDED = [(0x0126, 400, "Ħ"), (0x62, 400, "b")]


def export(rows, finisher=None):
    return pdf.layout(proof.document(rows)).write_pdf(finisher=finisher)


def run_poppler(program, arguments, data):
    return subprocess.check_output([poppler_program(program), *arguments], input=data)


def raw_text(data):
    return run_poppler("pdftotext", ["-raw", "-", "-"], data).decode()


def letter_outlines(data):
    """Visible outline of the single letter inside each specimen's brackets."""
    svg = run_poppler("pdftocairo", ["-svg", "-", "-"], data)
    tree = ElementTree.fromstring(svg)
    paths = {
        node.get("id"): tuple(path.get("d") for path in node.findall(".//{*}path"))
        for node in tree.iter()
        if node.get("id")
    }
    by_row = defaultdict(list)
    for use in tree.findall(".//{*}use"):
        reference = use.get("{http://www.w3.org/1999/xlink}href").removeprefix("#")
        by_row[use.get("y")].append(paths[reference])
    return [row[-2] for row in by_row.values()]


def dereference(output, reference):
    return output.objects[int(reference.split()[0])]


def use_latin_font_program_for_extended(document, output):
    """Model the old Latin/Extended mix-up at the embedded-font boundary."""
    descriptors = {}
    for obj in output.objects:
        if isinstance(obj, pydyf.Dictionary) and obj.get("Subtype") == "/CIDFontType2":
            family = obj["BaseFont"].decode().partition("+")[2]
            descriptors[family] = dereference(output, obj["FontDescriptor"])
    descriptors["Report-Overpass-Ext"]["FontFile2"] = descriptors["Report-Overpass"]["FontFile2"]


def test_glyph_verdict_tracks_the_embedded_letter_seen_by_an_independent_reader(renderer):
    correct = export(EXTENDED)
    wrong = export(EXTENDED, use_latin_font_program_for_extended)
    hbar, latin_b = letter_outlines(correct)
    assert hbar and latin_b and hbar != latin_b
    assert letter_outlines(wrong) == [latin_b, latin_b]
    assert not proof.misprinted(raw_text(wrong), EXTENDED)
    assert not proof.misdrawn(correct, EXTENDED)
    assert (0x126, 400) in {(key, weight) for key, weight, _ in proof.misdrawn(wrong, EXTENDED)}


def first_page(output):
    return dereference(output, output.page_references[0])


def blank_page(document, output):
    # Simulate a page export dropping its contents. The unused stream is still in the file.
    blank = pydyf.Stream()
    output.add_object(blank)
    first_page(output)["Contents"] = blank.reference


def test_an_unused_content_stream_cannot_satisfy_a_missing_page_line(renderer):
    data = export(EXTENDED, blank_page)
    assert not raw_text(data).strip()
    assert len(proof.misprinted(raw_text(data), EXTENDED)) == 2
    assert len(proof.misdrawn(data, EXTENDED)) == 2


def test_three_weight_labels_require_three_actual_overpass_weights(renderer):
    rows = [(65, weight, "A") for weight in (400, 600, 700)]
    correct = export(rows)
    html = proof.document(rows)
    for weight in (600, 700):
        html = html.replace(f"font-weight: {weight}", "font-weight: 400")
    regular_only = pdf.render_document(html)
    good = letter_outlines(correct)
    single = letter_outlines(regular_only)
    assert len(set(good)) == 3 and single == [good[0]] * 3
    assert not proof.misprinted(raw_text(regular_only), rows)
    assert not proof.misdrawn(correct, rows)
    assert {(key, weight) for key, weight, _ in proof.misdrawn(regular_only, rows)} >= {
        (65, 600),
        (65, 700),
    }


def test_on_page_check_command_refuses_the_full_font_specimen_with_a_wrong_face(renderer, tmp_path):
    data = export(proof.lines(), use_latin_font_program_for_extended)
    assert not proof.misprinted(raw_text(data))
    target = tmp_path / "font-specimen.pdf"
    target.write_bytes(data)
    with pytest.raises(CommandError):
        call_command(
            "print_proof", str(target), glyphs=True, stdout=io.StringIO(), stderr=io.StringIO()
        )


def ascii85_page(document, output):
    """A valid alternative stream filter. A reader can either handle it or refuse it."""
    stream = dereference(output, first_page(output)["Contents"])
    stream.stream = [base64.a85encode(b"\n".join(stream.stream)) + b"~>"]
    stream.compress = False
    stream.extra["Filter"] = "/ASCII85Decode"


def test_an_unreadable_encoded_page_is_reported(renderer):
    data = export(EXTENDED, ascii85_page)
    assert not proof.misprinted(raw_text(data), EXTENDED)
    # This checker only implements the raw and Flate text forms.
    assert len(proof.misdrawn(data, EXTENDED)) == len(EXTENDED)


def unknown_family(document, output):
    for obj in output.objects:
        if isinstance(obj, pydyf.Dictionary) and "BaseFont" in obj:
            obj["BaseFont"] = obj["BaseFont"].replace(b"Report-Overpass", b"Unlisted-Family")


def test_an_unlinked_font_is_reported(renderer):
    data = export(EXTENDED, unknown_family)
    assert len(proof.misdrawn(data, EXTENDED)) == len(EXTENDED)


def test_joined_letters_and_contextual_arrows_are_reported(renderer, monkeypatch):
    rows = [("Q001", 400, "fi"), ("Q002", 600, "|v"), ("Q003", 700, "->")]
    assert not proof.misdrawn(export(rows), rows)
    original, count = re.subn(
        r"html, html \* \{ font-feature-settings: [^}]*\}\n", "", pdf.BASE_STYLESHEET
    )
    assert count == 1
    monkeypatch.setattr(pdf, "BASE_STYLESHEET", original)
    issued = export(rows)
    assert {(key, weight) for key, weight, _ in proof.misdrawn(issued, rows)} == {
        (key, weight) for key, weight, _ in rows
    }


@pytest.mark.parametrize("actual", ["B", "", "AA", "AB"])
def test_mismatched_missing_and_extra_characters_are_reported(renderer, actual):
    rows = [(65, 400, "A")]
    data = export([(65, 400, actual)])
    assert [(key, weight) for key, weight, _ in proof.misdrawn(data, rows)] == [(65, 400)]


def test_duplicate_missing_label_and_unreadable_file_are_reported(renderer):
    assert len(proof.misdrawn(export(EXTENDED + EXTENDED), EXTENDED)) == 2
    assert len(proof.misdrawn(export([(0x44, 400, "D")]), EXTENDED)) == 2
    for broken in (b"", b"%PDF-1.7\nIncomplete specimen\n"):
        assert len(proof.misdrawn(broken, EXTENDED)) == 2
