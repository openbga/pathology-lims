"""Compare accepted textual operators, arrows and ligatures in actual report PDFs.

Review round 6, the reviewer's module adopted (SO20): no glyph substitution in the report."""

import io
import re
import subprocess
import unicodedata
from xml.etree import ElementTree

import pytest
from PIL import Image, ImageChops, ImageOps

from core import pdf
from reports.render import Unprintable, render_html, render_pdf
from reports.tests.conftest import poppler_program
from reports.tests.test_render import content

# Every contextual substitution in the served Overpass Latin face. The upward and downward
# arrows are mapped by that face itself; the other four explicit arrows are drawn by DejaVu.
ARROWS = [
    ("->", "→"),
    ("<-", "←"),
    ("<->", "↔"),
    ("^|", "↑"),
    ("|v", "↓"),
    ("^|v", "↕"),
]
ARROW_IDS = ["right", "left", "both", "up", "down", "vertical-both"]


def run(program, args, data):
    return subprocess.run(
        [poppler_program(program), *args], input=data, capture_output=True, check=True
    ).stdout


def spelling(text):
    # Exclude Poppler's placement of blanks as an explanation for a substituted character.
    return unicodedata.normalize("NFC", "".join(text.split()))


def passages_in_report(first, second):
    doc = content()
    doc["diagnoses"][0]["microscopic"] = ""
    passage = f"[{first};{second}]"
    doc["diagnoses"][0]["diagnosis"] = "Body" + passage
    doc["signature"]["signer"]["name"] = "Signer" + passage
    doc["parts"][0]["site"] = "Part" + passage
    return doc


@pytest.mark.parametrize(
    ("first", "second"),
    [(f"A{typed}B", f"A{symbol}B") for typed, symbol in ARROWS]
    + [
        ("R7|v2", "R7↓2"),
        ("5,^|,10", "5,↑,10"),
        ("||v", "|↓"),
        ("^^|", "^↑"),
        ("x|v+5", "x↓+5"),
        ("x^|v", "x↑v"),
        ("a<-->b", "a←→b"),
        ("affix", "aﬃx"),
        ("1⁄2", "½"),
        ("3...5", "3…5"),
    ],
    ids=ARROW_IDS
    + [
        "version-identifier",
        "comma-separated",
        "repeated-bar",
        "repeated-caret",
        "expression",
        "overlapping-operator",
        "adjacent-horizontal",
        "latin-ligature",
        "fraction",
        "ellipsis",
    ],
)
def test_adjacent_accepted_characters_keep_their_spelling_in_all_three_weights(
    renderer, first, second
):
    mismatches = []
    for left, right in ((first, second), (second, first)):
        expected = spelling(f"{left};{right}")
        try:
            data = render_pdf(passages_in_report(left, right))
        except Unprintable as exc:
            assert set(exc.fields) == {
                "the diagnosis of part A",
                "part A's source",
                "the signer's name",
            }
            continue
        for flag in ("-raw", "-layout"):
            text = run("pdftotext", [flag, "-", "-"], data).decode()
            for label, count in (("Body", 1), ("Signer", 1), ("Part", 2)):
                values = re.findall(rf"{label}\[([^\]]*)\]", text)
                assert len(values) == count, (label, flag, values)
                for value in values:
                    if spelling(value) != expected:
                        mismatches.append((flag, label, expected, spelling(value)))
    assert not mismatches, mismatches


def history_ink(data):
    # Use the bounding box only to locate the clinical-history row. The equality comparison
    # uses its rasterized pixels, independent of the PDF's character mappings.
    words = ElementTree.fromstring(run("pdftotext", ["-bbox", "-", "-"], data)).findall(
        ".//{*}word"
    )
    (anchor,) = [word for word in words if word.text == "ProbeStart"]
    left = round(4 * float(anchor.attrib["xMin"])) - 6
    top = round(4 * float(anchor.attrib["yMin"])) - 12
    png = run(
        "pdftoppm",
        [
            "-r",
            "288",
            "-x",
            str(left),
            "-y",
            str(top),
            "-W",
            "800",
            "-H",
            "90",
            "-f",
            "1",
            "-l",
            "1",
            "-singlefile",
            "-png",
        ],
        data,
    )
    image = Image.open(io.BytesIO(png)).convert("L")
    return image.crop(ImageOps.invert(image).getbbox())


def equal_ink(left, right):
    return left.size == right.size and ImageChops.difference(left, right).getbbox() is None


@pytest.mark.parametrize(("typed", "symbol"), ARROWS, ids=ARROW_IDS)
def test_textual_operator_has_its_literal_visible_characters(renderer, typed, symbol):
    doc = content(text="Synthetic observation.")
    doc["diagnoses"][0]["microscopic"] = ""
    doc["case"]["clinical_history"] = f"ProbeStart R7{typed}2 ProbeEnd"
    try:
        actual = history_ink(render_pdf(doc))
    except Unprintable as exc:
        assert exc.fields == ("the clinical history",)
        return
    # The same template, text, fonts and weight; disable just the contextual shaping feature
    # in the control so the individual ASCII characters are visible.
    html = render_html(doc).replace(
        "</style>", "body { font-variant-ligatures: no-contextual; }</style>"
    )
    literal = history_ink(pdf.render_document(html))
    doc["case"]["clinical_history"] = f"ProbeStart R7{symbol}2 ProbeEnd"
    explicit = history_ink(render_pdf(doc))
    assert equal_ink(actual, literal), (
        typed,
        symbol,
        "same pixels as explicit arrow",
        equal_ink(actual, explicit),
    )
