"""Compare accepted strings together, in both orders, with their text in the finished PDF.

Review round 5, the reviewer's module adopted (SO20, SO21): a letter is one character, so a
letter and an accent left over once composed are refused, naming the field."""

import io
import subprocess
import unicodedata
from xml.etree import ElementTree

import pytest
from PIL import Image, ImageChops, ImageOps

from reports.render import Unprintable, render_pdf
from reports.tests.conftest import poppler_program
from reports.tests.test_render import content


def letter_text(value):
    # Whitespace inserted by an extractor cannot account for a missing or substituted base.
    return unicodedata.normalize("NFC", "".join(value.split()))


def read(data, flags):
    return subprocess.run(
        [poppler_program("pdftotext"), flags, "-", "-"],
        input=data,
        capture_output=True,
        check=True,
    ).stdout


def patient_pdf(family, given):
    doc = content(family_name=family, given_names=given)
    doc["diagnoses"][0]["microscopic"] = ""
    return render_pdf(doc)


def names_from_pdf(data, flags):
    text = read(data, flags).decode()
    line = text.partition("Patient")[2].partition("Patient number")[0]
    first, second = line.split(",")
    return letter_text(first), letter_text(second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("AnἨ\u0323la", "AnἈ\u0323la"),
        ("AnӐ\u0323la", "AnӖ\u0323la"),
        ("Anẻ\u0331la", "Anẽ\u0331la"),
        ("AnЁla", "AnЁ\u0323la"),
        ("Anϳ\u0301la", "Anј\u0301la"),
        ("Anọ\u0328la", "Anǫ\u0323la"),
        ("Anẹ\u0327la", "Anȩ\u0323la"),
        ("Aně\u0323la", "Anẹ\u030cla"),
    ],
    ids=[
        "greek-eta-alpha",
        "cyrillic-a-ie",
        "latin-hook-tilde",
        "plain-marked-cyrillic",
        "greek-yot-cyrillic-je",
        "ogonek-and-dot",
        "cedilla-and-dot",
        "caron-and-dot",
    ],
)
@pytest.mark.parametrize("reverse", [False, True], ids=["first-order", "other-order"])
def test_names_with_an_accent_left_over_are_refused_naming_the_field(
    renderer, first, second, reverse
):
    names = (second, first) if reverse else (first, second)
    with pytest.raises(Unprintable) as refused:
        patient_pdf(*names)
    assert refused.value.fields == ("the patient's name",)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("AnἨla", "AnἈla"),
        ("AnӐla", "AnӖla"),
        ("Anẻla", "Anẽla"),
        ("AnЁla", "AnЕla"),
        ("Anϳla", "Anјla"),
    ],
    ids=[
        "greek-eta-alpha",
        "cyrillic-a-ie",
        "latin-hook-tilde",
        "plain-cyrillic",
        "greek-yot-cyrillic-je",
    ],
)
@pytest.mark.parametrize("reverse", [False, True], ids=["first-order", "other-order"])
def test_distinct_patient_names_keep_their_letters_if_the_pair_is_printed(
    renderer, first, second, reverse
):
    names = (second, first) if reverse else (first, second)
    assert all(unicodedata.is_normalized("NFC", name) for name in names)
    data = patient_pdf(*names)
    found = {flag: names_from_pdf(data, flag) for flag in ("-raw", "-layout")}
    assert found == dict.fromkeys(found, names)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("µm", "μm"),
        ("Anϳla", "Anјla"),
        ("ϐϵϖ", "βεπ"),
        ("ﬁeld", "field"),
        ("Ĳzer", "IJzer"),
        ("AnKla", "AnKla"),
        ("AnΩla", "AnΩla"),
        ("Anα\u0313\u0301\u0345la", "Anᾄla"),
    ],
    ids=[
        "micro-and-mu",
        "unaccented-yot-and-je",
        "greek-symbol-letters",
        "presentation-ligature",
        "latin-ij",
        "kelvin-alias",
        "ohm-alias",
        "greek-iota-breathing-accent",
    ],
)
def test_canonical_and_compatibility_pairs_each_keep_their_spelling(renderer, first, second):
    for names in ((first, second), (second, first)):
        data = patient_pdf(*names)
        expected = tuple(map(letter_text, names))
        found = {flag: names_from_pdf(data, flag) for flag in ("-raw", "-layout")}
        assert found == dict.fromkeys(found, expected)


def history_ink(first, second):
    doc = content(text="AnchorDx " + first + " EndDx")
    doc["diagnoses"][0]["microscopic"] = ""
    doc["case"]["clinical_history"] = "AnchorHx " + second + " EndHx"
    data = render_pdf(doc)
    words = ElementTree.fromstring(read(data, "-bbox")).findall(".//{*}word")
    (anchor,) = [word for word in words if word.text == "AnchorHx"]
    # At four pixels per point, position the crop relative to the printed history line.
    # Trim it to its own ink, so differences in page position cannot affect the comparison.
    left = round(4 * float(anchor.attrib["xMin"])) - 10
    top = round(4 * float(anchor.attrib["yMin"])) - 15
    raster = subprocess.run(
        [
            poppler_program("pdftoppm"),
            "-r",
            "288",
            "-x",
            str(left),
            "-y",
            str(top),
            "-W",
            "650",
            "-H",
            "100",
            "-f",
            "1",
            "-l",
            "1",
            "-singlefile",
            "-png",
        ],
        input=data,
        capture_output=True,
        check=True,
    ).stdout
    image = Image.open(io.BytesIO(raster)).convert("L")
    return image.crop(ImageOps.invert(image).getbbox())


def same_ink(left, right):
    return left.size == right.size and ImageChops.difference(left, right).getbbox() is None


def test_an_earlier_greek_name_does_not_change_the_other_names_printed_ink(renderer):
    # The letters alone: with the reviewer's dot below each, the report is refused.
    eta, alpha = "AnἨla", "AnἈla"
    eta_alone, alpha_alone = history_ink("Neutral", eta), history_ink("Neutral", alpha)
    after_alpha, after_eta = history_ink(alpha, eta), history_ink(eta, alpha)
    assert not same_ink(eta_alone, alpha_alone)
    assert same_ink(after_alpha, eta_alone)
    assert same_ink(after_eta, alpha_alone)
