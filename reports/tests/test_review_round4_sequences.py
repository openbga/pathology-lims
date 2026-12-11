"""Read words from a real, synthetic report PDF, including its header, inline spans and table.

Review round 4, the reviewer's module adopted (SO20)."""

import re
import subprocess
import unicodedata
from collections import Counter
from xml.etree import ElementTree

import pytest

from reports.render import render_pdf
from reports.tests.conftest import poppler_program
from reports.tests.test_render import content


def report_with(value):
    doc = content()
    doc["laboratory"] = {"name": f"Lab[{value}]", "address": [f"Address[{value}]"]}
    doc["patient"]["family_name"] = f"Patient[{value}]"
    doc["parts"][0].update(site=f"Source[{value}]", gross=f"Gross[{value}]")
    doc["diagnoses"][0].update(
        diagnosis=f"Diagnosis[{value}]",
        comment=f"Comment[{value}]",
        microscopic=f"Microscopic[{value}]",
    )
    doc["case"]["clinical_history"] = f"History[{value}]"
    doc["signature"]["signer"]["name"] = f"Signer[{value}]"
    return doc


def extract(data, mode):
    return subprocess.run(
        [poppler_program("pdftotext"), mode, "-", "-"],
        input=data,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")


def nfc(text):
    return unicodedata.normalize("NFC", text)


def check_passages(text, word, spaced=False):
    # The laboratory name occurs in the address and in the running header. The part's
    # source heads each of the diagnosis, microscopic and gross sections.
    expected = Counter(
        {
            "Lab": 2,
            "Address": 1,
            "Patient": 1,
            "Source": 3,
            "Gross": 1,
            "Diagnosis": 1,
            "Comment": 1,
            "Microscopic": 1,
            "History": 1,
            "Signer": 1,
        }
    )
    actual = re.findall(r"(" + "|".join(expected) + r")\[([^\]]*)\]", text)
    assert Counter(key for key, _ in actual) == expected
    if spaced:
        # Poppler's -raw reading puts a space inside a letter that carries a positioned mark and has
        # no single character (Ю́, ə̄): the file holds the letter and its mark, so the letters and
        # marks are compared without whitespace, as the equivalents test compares them.
        actual = [(key, "".join(value.split())) for key, value in actual]
    changed = [(key, value) for key, value in actual if nfc(value) != nfc(word)]
    assert not changed, changed


@pytest.mark.parametrize(
    "word",
    [
        "office-oﬃce-ff-ﬀ-fi-ﬁ-fl-ﬂ",
        "IJĲijĳ-DZǱDzǲdzǳ",
        "a<&>b",
        "Nguyễn",
        "Nguye\u0302\u0303n",
        "ᾄνθος",
        "α\u0313\u0301\u0345νθος",
        "Йо",
        "И\u0306о",
        "Ю\u0301лия",
        "ə\u0304lena",
    ],
    ids=[
        "latin-ligatures",
        "latin-digraphs",
        "html-escaped",
        "vietnamese-composed",
        "vietnamese-decomposed",
        "greek-composed",
        "greek-decomposed",
        "cyrillic-composed",
        "cyrillic-decomposed",
        "cyrillic-stress",
        "schwa-macron",
    ],
)
def test_an_accepted_word_survives_the_actual_report_contexts(renderer, word):
    data = render_pdf(report_with(word))
    check_passages(extract(data, "-raw"), word, spaced=word in SPACED)


# Letters with a positioned mark and no single character of their own (scope: not a defect of the
# file; see check_passages).
SPACED = {"\u042e\u0301\u043b\u0438\u044f", "\u0259\u0304lena"}


def test_composed_and_decomposed_spellings_in_one_finished_pdf(renderer):
    # Adjacent spellings in one font subset can share glyphs. Preserve the letters and their
    # marks through extraction, allowing only canonical Unicode equivalence.
    value = "É\u00b7E\u0301/Ē\u00b7E\u0304/ΐ\u00b7ι\u0308\u0301/Й\u00b7И\u0306"
    data = render_pdf(report_with(value))
    check_passages(extract(data, "-raw"), value)


def test_a_wrapped_unbroken_word_keeps_every_character_inside_the_page(renderer):
    piece = "ŁódźΩЖ"
    token = "WrapStart" + piece * 34 + "WrapEnd"
    doc = content(text=token)
    doc["diagnoses"][0]["microscopic"] = ""
    data = render_pdf(doc)
    root = ElementTree.fromstring(extract(data, "-bbox-layout"))
    output = []
    lines = 0
    active = False
    for page in root.findall(".//{*}page"):
        width = float(page.attrib["width"])
        for line in page.findall(".//{*}line"):
            used = False
            for word in line.findall("{*}word"):
                value = "".join(word.itertext())
                if "WrapStart" in value:
                    active = True
                if active:
                    used = True
                    assert 0 <= float(word.attrib["xMin"]) < float(word.attrib["xMax"]) <= width
                    output.append(value)
                if "WrapEnd" in value:
                    active = False
            lines += int(used)
    assert not active and lines > 1
    assert nfc("".join(output)) == nfc(token)
