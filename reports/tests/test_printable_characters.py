"""What a report prints is what has been proven to print (core.pdf.ACCEPTED, reports.proof): every
accepted character, printed in each weight a report prints a value in, comes back as itself from
the finished file, read with Poppler; any other character refuses the sign-out, naming its field.
Synthetic text only."""

import io
import re
import subprocess
import unicodedata
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from fontTools.ttLib import TTFont

from core import pdf
from reports import proof
from reports.render import composed
from reports.tests.conftest import poppler_program

REPORT = Path(settings.BASE_DIR, "reports/templates/reports/report.html")


def test_every_accepted_character_comes_back_as_itself_in_every_weight(renderer):
    data = proof.render()
    text = subprocess.run(
        [poppler_program("pdftotext"), "-raw", "-", "-"],
        input=data,
        capture_output=True,
        check=True,
    ).stdout.decode()
    failed = proof.misprinted(text)
    assert not failed, [f"U+{point:04X} at {weight}: {came!r}" for point, weight, came in failed]
    # Printed from each served family (the Latin Extended letters from their own), and no other.
    listing = subprocess.run(
        [poppler_program("pdffonts"), "-"], input=data, capture_output=True, check=True
    ).stdout.decode()
    faces = {line.split()[0].split("+", 1)[-1] for line in listing.splitlines()[2:]}
    extended = {face for face in faces if face.startswith("Report-Overpass-Ext")}
    latin = {face for face in faces if face.startswith("Report-Overpass")} - extended
    wide = {face for face in faces if face.startswith("Report-DejaVu-Sans")}
    assert latin and extended and wide and faces == latin | extended | wide, faces


def test_every_accepted_letter_typed_as_its_parts_comes_back_composed_in_every_weight(renderer):
    # As a report prints a value: composed (NFC) where it is rendered (reports.render.composed).
    of = proof.decomposed_lines()
    assert {point for point, _, _ in of} == {
        point
        for point in pdf.ACCEPTED
        if unicodedata.category(chr(point)).startswith("L")
        and unicodedata.decomposition(chr(point))
        and not unicodedata.decomposition(chr(point)).startswith("<")
    }
    data = proof.render(of, spell=composed)
    text = subprocess.run(
        [poppler_program("pdftotext"), "-raw", "-", "-"],
        input=data,
        capture_output=True,
        check=True,
    ).stdout.decode()
    failed = proof.misprinted(text, of)
    assert not failed, [f"U+{point:04X} at {weight}: {came!r}" for point, weight, came in failed]


def test_the_proof_holds_every_accepted_character_in_each_weight_a_report_prints_a_value_in():
    # The report's own weights: its text (400), the signer (600), the laboratory's name and the
    # parts' headings (700, also the headings' default).
    weights = {int(weight) for weight in re.findall(r"font-weight:\s*(\d+)", REPORT.read_text())}
    assert weights | {400, 700} == set(proof.WEIGHTS)
    assert {(point, weight) for point, weight, _ in proof.lines()} == {
        (point, weight) for point in pdf.ACCEPTED for weight in proof.WEIGHTS
    }


def test_a_letter_is_one_character_no_combining_mark_is_accepted():
    # So every accepted character is drawn by one glyph with its own text (reports.proof).
    marks = {p for p in pdf.ACCEPTED if unicodedata.category(chr(p)) in ("Mn", "Mc", "Me")}
    assert not marks, [f"U+{point:04X}" for point in sorted(marks)]
    assert proof.sample(0x0126) == "\u0126"


def test_a_space_is_proven_as_a_blank_between_two_letters():
    assert proof.sample(0x00A0) == "a\u00a0b"
    blank = "00A0/400 [a\u00a0b]"
    for came in ("a b", "ab", "a\u00a0b"):
        assert proof.misprinted(proof_as_read(**{blank: f"00A0/400 [{came}]"})) == []
    for came in ("a-b", "b a", "a  b", "a"):
        assert proof.misprinted(proof_as_read(**{blank: f"00A0/400 [{came}]"})) == [
            (0x00A0, 400, came)
        ]
    # The letters on two lines: the line holds neither.
    parted = proof_as_read(**{blank: "00A0/400 [a\nb]"})
    assert proof.misprinted(parted) == [(0x00A0, 400, None)]


# Every space (Zs) a served face holds, but the Ogham space mark, which DejaVu Sans draws as a
# stroke; no face holds the ideographic space (U+3000).
SPACES = {0x0020, 0x00A0, *range(0x2000, 0x200B), 0x202F, 0x205F}


def test_the_spaces_on_the_list_are_the_blanks_a_served_face_holds():
    every = {point for point in range(0x3001) if unicodedata.category(chr(point)) == "Zs"}
    assert every & pdf.ACCEPTED == SPACES
    assert every - SPACES == {0x1680, 0x3000}
    held = set()
    for face in pdf.FACES:
        font = TTFont(face.path())
        cmap = font.getBestCmap()
        for point in every & set(cmap):
            held.add(point)
            if point in SPACES:  # a blank glyph: no outline
                assert font["glyf"][cmap[point]].numberOfContours == 0, f"U+{point:04X}"
    assert held == SPACES | {0x1680}


def proof_as_read(**changed):
    """The proof's text as pdftotext would give it back, with `changed` lines ({line: text})."""
    lines = [f"{point:04X}/{weight} [{text}]" for point, weight, text in proof.lines()]
    return "\n".join(changed.get(line, line) for line in lines)


AMACRON = f"0100/400 [{chr(0x0100)}]"


def test_the_check_names_each_line_that_did_not_come_back_as_itself():
    assert proof.misprinted(proof_as_read()) == []
    # A space lost to kerning before the text, and a page break, change nothing.
    assert proof.misprinted(proof_as_read(**{"0041/400 [A]": "\f0041/400[A]"})) == []
    bad = proof_as_read(**{AMACRON: "0100/400 [A \u0100 ]", f"0126/700 [{chr(0x126)}]": ""})
    assert proof.misprinted(bad) == [(0x0100, 400, "A \u0100 "), (0x0126, 700, None)]
    assert proof.misprinted(proof_as_read() + "\n0041/600 [A]") == [(0x0041, 600, "A")]


def test_the_command_checks_the_text_read_back(tmp_path):
    path = tmp_path / "proof.txt"
    path.write_text(proof_as_read(), encoding="utf-8")
    out = io.StringIO()
    call_command("print_proof", str(path), check=True, stdout=out)
    assert "came back as itself" in out.getvalue()
    path.write_text(proof_as_read(**{AMACRON: "0100/400 [A \u0100 ]"}), encoding="utf-8")
    err = io.StringIO()
    with pytest.raises(CommandError, match="1 of"):
        call_command("print_proof", str(path), check=True, stderr=err)
    assert "U+0100 at weight 400" in err.getvalue()


def test_the_command_writes_the_proof(renderer, tmp_path):
    path = tmp_path / "proof.pdf"
    call_command("print_proof", str(path), stdout=io.StringIO())
    assert path.read_bytes().startswith(b"%PDF-")


def test_no_two_served_files_share_a_family_weight_and_style():
    # Every face is upright; a family of several files differs by weight.
    assert len({(face.family, face.weight) for face in pdf.FACES}) == len(pdf.FACES)
    assert pdf.FAMILIES == tuple(dict.fromkeys(face.family for face in pdf.FACES))
    stack = ", ".join(f'"{family}"' for family in pdf.FAMILIES)
    assert pdf.BASE_STYLESHEET.endswith(f"html {{ font-family: {stack}; }}\n")
    assert "font-style" not in pdf.BASE_STYLESHEET


def test_every_accepted_character_is_held_by_the_face_that_draws_it():
    assert pdf.printable() == pdf.ACCEPTED


@pytest.mark.parametrize(
    "text",
    [
        "\u0531\u0562",  # Armenian
        "\u05d0\u05d1",  # Hebrew
        "\u0639\u064a\u0646",  # Arabic
        "\u2603",  # a symbol of another block
        "Example\u200bname",  # a zero-width space
        "Example\u1680name",  # the Ogham space mark, drawn as a stroke
        "Example\u3000name",  # the ideographic space, which no face holds
        "Example\u202ename",  # a right-to-left override
        "Exam\u00adple",  # a soft hyphen
        "D\u00b4Example",  # a spacing accent
        "\u01c4",  # a digraph letter
        "Example\x0bname",  # a control character other than a line break or a tab
    ],
)
def test_a_character_off_the_list_is_refused_even_where_a_face_holds_it(text):
    with pytest.raises(pdf.UnprintableText) as refused:
        pdf.check_printable([("the patient's name", text)])
    assert refused.value.fields == ("the patient's name",)
    assert text not in str(refused.value)


def test_the_list_decides_not_the_faces():
    """DejaVu Sans holds these, and they are refused."""
    regular = set(TTFont(pdf.WIDE_FONT_DIR / pdf.WIDE_FONTS[0], lazy=True).getBestCmap())
    for point in (0x0531, 0x05D0, 0x2603, 0x200B, 0x00AD, 0x1680, 0x00B4):
        assert point in regular and point not in pdf.ACCEPTED, f"U+{point:04X}"


def test_the_scripts_the_help_names_are_accepted():
    for text in (
        "\u017dlu\u0165ou\u010dk\u00fd, fa\u00e7ade, \u00d8re, \u0152uvre, \u0141\u00f3d\u017a",
        "\u0126\u0259lena, \u0112riks B\u0113rzi\u0146\u0161, Nguy\u1ec5n",
        "\u1f08\u03bd\u03b5\u03bb\u03af\u03bd\u03b1, \u0391\u03b8\u03ae\u03bd\u03b1",
        "\u0410\u0432\u0435\u043d\u0430, \u0490\u0430\u043d\u043d\u0430, \u040e",
        "7 \u00b1 2 \u00b5m \u00b7 3 \u00b0C \u2013 5 \u2264 6 \u00d7 10\u2079",
        "\u201cquoted\u201d \u2018single\u2019 \u2116 1 \u00bd \u20ac \u2026",
        "line one\nline two\ttabbed\r\n",
        # Spaces a word processor puts in: no-break, narrow no-break, thin, figure, en, em.
        "7\u00a0mm, 5\u202f%, 3\u2009cm, 10\u2007000, a\u2002b\u2003c",
    ):
        pdf.check_printable([("the field", text)])


@pytest.mark.parametrize(
    "text",
    [
        "\u0301",  # a combining accent on its own
        "Example \u0301name",  # after a space
        "7\u0301",  # after a digit
        "\u042e\u0301\u043b\u0438\u044f",  # a letter and an accent with no single character
        "\u0259\u0304lena",
        "An\u1ecd\u0328la",  # two accents, composing to a letter and one accent left over
        "q\u0301\u0323",
    ],
)
def test_an_accent_left_over_once_composed_is_refused(text):
    with pytest.raises(pdf.UnprintableText) as refused:
        pdf.check_printable([("the patient's name", composed(text))])
    assert refused.value.fields == ("the patient's name",)


@pytest.mark.parametrize(
    ("text", "printed"),
    [
        ("e\u0301", "\u00e9"),
        ("e\u0323\u0302", "\u1ec7"),  # in either order
        ("e\u0302\u0323", "\u1ec7"),
        ("\u03b1\u0313\u0301\u0345", "\u1f84"),
        ("\u0418\u0306", "\u0419"),
    ],
)
def test_a_letter_typed_with_its_accents_apart_prints_when_they_form_one_character(text, printed):
    assert composed(text) == printed
    pdf.check_printable([("the patient's name", composed(text))])
