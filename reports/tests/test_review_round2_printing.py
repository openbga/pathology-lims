"""Independent verification of SO01, SO08 and SO13 (review round 2, the reviewer's module adopted:
what prints is decided from the served faces, and no handler receives the renderer's text). All
report values are invented."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import pytest

from patients.services import update_patient
from reports.models import ReportFile
from reports.render import Unprintable, render_pdf
from reports.tests.conftest import nothing_signed
from reports.tests.test_pages import html, post, seen_on, sign_url
from reports.tests.test_render import content


def poppler(program, options, data):
    path = shutil.which(program)
    if not path:
        pytest.skip(f"{program} is needed to inspect the finished PDF")
    return subprocess.check_output([path, *options], input=data)


def short_report(**patient):
    source = content(**patient)
    source["diagnoses"][0]["microscopic"] = ""
    return source


def test_issued_multilingual_names_remain_readable(renderer):
    for name in ["Žanéta Élin", "Νεφάρα", "Журека", "عينارة", "森山", "한숲"]:
        try:
            issued = render_pdf(short_report(family_name=name))
        except Unprintable as exc:
            # Some system installations have no face for these scripts.
            assert name != "Žanéta Élin"  # the bundled Overpass subsets cover it
            assert exc.fields == ("the patient's name",)
            assert name not in str(exc)
            continue
        words = poppler("pdftotext", ["-raw", "-", "-"], issued).decode()
        assert name in words
        assert "LastResort" not in poppler("pdffonts", ["-"], issued).decode()


def test_distinct_ideographs_in_issued_patient_names_have_distinct_printed_shapes(renderer):
    # Two assigned CJK ideographs (Extension H). A block placeholder face can accept both
    # without raising a missing-glyph warning; PDF extraction still returns the input text.
    pages = []
    for char in ("\U00031350", "\U00031351"):
        try:
            issued = render_pdf(short_report(family_name="Invented" + char))
        except Unprintable as exc:
            assert exc.fields == ("the patient's name",)
            continue
        words = poppler("pdftotext", ["-raw", "-", "-"], issued).decode()
        assert char in words
        pixels = poppler(
            "pdftoppm", ["-f", "1", "-l", "1", "-scale-to", "1000", "-singlefile", "-"], issued
        )
        assert pixels.startswith(b"P6")
        pages.append(hashlib.sha256(pixels).digest())
    if len(pages) == 2:
        assert pages[0] != pages[1], "Two different patient names have identical printed pixels"


def test_maximum_length_printable_values_and_closing_survive_pagination(renderer):
    source = content(diagnoses=3, demonstration=True, family_name="Y" * 80, given_names="J" * 120)
    source["laboratory"].update(name="W" * 160, address=["V" * 160])
    source["parts"][0]["site"] = "Q" * 200
    source["signature"]["signer"]["name"] = "X" * 150
    source["case"]["clinical_history"] = "\n".join(["Invented line."] * 60)
    issued = render_pdf(source)
    xml = ElementTree.fromstring(poppler("pdftotext", ["-bbox", "-", "-"], issued))
    pages = xml.findall(".//{*}page")
    assert len(pages) > 1
    per_page = []
    for page in pages:
        width, height = float(page.attrib["width"]), float(page.attrib["height"])
        words = page.findall(".//{*}word")
        for word in words:
            # Poppler's bounding boxes are in physical PDF points.
            assert 0 <= float(word.attrib["xMin"]) <= float(word.attrib["xMax"]) <= width + 0.5
            assert 0 <= float(word.attrib["yMin"]) <= float(word.attrib["yMax"]) <= height + 0.5
        per_page.append(" ".join(word.text or "" for word in words))
    for text in per_page:
        assert text.count("W") >= 160  # full name repeated in each running header
    all_text = "".join(per_page)
    for marker, length in {"Y": 80, "J": 120, "V": 160, "Q": 3 * 200, "X": 150}.items():
        assert all_text.count(marker) == length, marker
    assert per_page[-1].count("X") == 150
    assert "Signed out by" in per_page[-1] and "End of report S26-000123-R1" in per_page[-1]
    assert all_text.count("End of report") == 1


# Fontconfig reads its inventory when its libraries initialize. Run a fresh renderer using just
# its vendored faces, independent of workstation fonts. The child neither opens nor needs a DB.
CHILD = """
import django
django.setup()
import io, json, logging, sys
from reports.render import render_pdf, Unprintable
from reports.tests.test_render import content

mode = sys.argv[1]
root_log, direct_log = io.StringIO(), io.StringIO()
logging.getLogger().addHandler(logging.StreamHandler(root_log))
if mode == "direct":
    logging.getLogger("weasyprint").addHandler(logging.StreamHandler(direct_log))
if mode == "quiet":
    logging.disable(logging.WARNING)
source = content(diagnoses=2, family_name="森山")
source["patient"]["identifier"]["value"] = "ID-山"
source["diagnoses"] = [{
    "parts": ["A", "B"],
    "diagnosis": "Invented finding.",
    "comment": "山",
    "microscopic": "",
}]
source["parts"][1]["gross"] = "森"
try:
    issued = bool(render_pdf(source))
    fields = []
except Unprintable as exc:
    issued = False
    fields = list(exc.fields)
print(json.dumps({
    "issued": issued,
    "fields": fields,
    "raw_root": any(mark in root_log.getvalue() for mark in ("森", "山", "68EE", "5C71")),
    "raw_direct": any(mark in direct_log.getvalue() for mark in ("森", "山", "68EE", "5C71")),
    "summary": "pdf.renderer_messages glyph=" in root_log.getvalue(),
}))
"""


def bundled_inventory(directory):
    fonts = directory / "fonts"
    fonts.mkdir()
    config = directory / "fonts.conf"
    config.write_text(
        f"<fontconfig><dir>{escape(str(fonts))}</dir>"
        f"<cachedir>{escape(str(directory / 'cache'))}</cachedir></fontconfig>"
    )
    return config


def render_with_bundled_fonts(directory, mode):
    config = bundled_inventory(directory)
    child = subprocess.run(
        [sys.executable, "-B", "-c", CHILD, mode],
        env={**os.environ, "FONTCONFIG_FILE": str(config), "XDG_CACHE_HOME": str(directory)},
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(child.stdout.splitlines()[-1])


def test_repeated_unprintable_characters_identify_all_fields_without_root_log_text(
    renderer, tmp_path
):
    observed = render_with_bundled_fonts(tmp_path, "ordinary")
    assert observed["fields"] == [
        "the patient's name",
        "the patient's identifier",
        "the comment on parts A, B",
        "part B's gross description",
    ]
    assert not observed["issued"] and not observed["raw_root"] and observed["summary"]


def test_an_application_handler_on_the_renderer_cannot_receive_patient_text(renderer, tmp_path):
    observed = render_with_bundled_fonts(tmp_path, "direct")
    assert not observed["issued"] and observed["summary"] and not observed["raw_root"]
    assert not observed["raw_direct"], "A handler configured on the renderer received patient text"


def test_refusing_a_missing_glyph_survives_an_application_wide_quiet_log_level(renderer, tmp_path):
    observed = render_with_bundled_fonts(tmp_path, "quiet")
    assert not observed["issued"], "Suppressing Python warnings allowed an unprintable report PDF"


@pytest.mark.django_db
@pytest.mark.parametrize("force_missing", [True, False], ids=["missing-face", "host-faces"])
def test_sign_page_refuses_or_issues_a_readable_name(
    client, signer, supervisor, drafted, renderer, tmp_path, monkeypatch, force_missing
):
    mark = "森山" if force_missing else "\U00031350"
    if force_missing:
        monkeypatch.setenv("FONTCONFIG_FILE", str(bundled_inventory(tmp_path)))
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        family_name="Invented" + mark,
        reason="Synthetic spelling correction.",
    )
    client.force_login(signer)
    preview = client.get(sign_url(drafted))
    assert preview.status_code == 200
    assert "a character the PDF cannot print (by the field that holds it" in html(preview)
    assert mark not in html(preview)
    response = post(client, drafted, seen=seen_on(preview))
    if response.status_code == 302:
        assert not force_missing, "Signing committed even though the name had no usable font"
        issued = bytes(ReportFile.objects.with_pdf().get(version__report__case=drafted).pdf)
        assert "LastResort" not in poppler("pdffonts", ["-"], issued).decode(), (
            "Sign-out committed a patient name printed with a block placeholder font"
        )
        return
    assert response.status_code == 200 and nothing_signed()
    page = html(response)
    assert "PDF cannot print a character in the patient's name" in page
    assert "ask your administrator for a font" in page
    assert mark not in page
