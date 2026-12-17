"""Final independent printing verification, using invented names, text and a valid logo (review
round 3, the reviewer's module adopted; SO17: the renderer is imported once, at the start; SO01: a
captured renderer warning reaches no handler)."""

import json
import os
import subprocess
import sys
import unicodedata
from textwrap import dedent
from xml.sax.saxutils import escape

import pytest
from django.conf import settings

from reports.render import Unprintable, render_pdf
from reports.tests.conftest import poppler_program
from reports.tests.test_render import content


def child_process(code, **env):
    return subprocess.run(
        [sys.executable, "-B", "-c", dedent(code)],
        cwd=settings.BASE_DIR,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=45,
        check=True,
    )


def child_observations(code, **env):
    return json.loads(child_process(code, **env).stdout.splitlines()[-1])


def test_mixed_scripts_and_combining_marks_survive_in_the_finished_file(renderer):
    pdftotext = poppler_program("pdftotext")
    pdffonts = poppler_program("pdffonts")
    # The Cyrillic letter typed as А and a separate breve: printed composed, as Ӑ.
    text = "Ħəlena · Ἀνελίνα · А\u0306вена"
    document = content(family_name=text, text="Invented measure 7 ± 2 µm.")
    issued = render_pdf(document)
    extracted = subprocess.check_output([pdftotext, "-layout", "-", "-"], input=issued).decode()
    assert unicodedata.normalize("NFC", text) in unicodedata.normalize("NFC", extracted)
    assert "Invented measure 7 ± 2 µm." in extracted
    listing = subprocess.check_output([pdffonts, "-"], input=issued).decode().splitlines()[2:]
    embedded = {line.split()[0].split("+")[-1] for line in listing}
    assert any(face.startswith("Report-Overpass") for face in embedded)
    assert any(face.startswith("Report-DejaVu-Sans") for face in embedded)
    assert all(face.startswith(("Report-Overpass", "Report-DejaVu-Sans")) for face in embedded)


def test_unsupported_ordinary_and_extension_characters_refuse_all_affected_fields(renderer):
    doc = content(family_name="Invented\U00031351")
    doc["diagnoses"][0]["comment"] = "Invented 한숲"
    doc["parts"][0]["gross"] = "Invented 森山"
    with pytest.raises(Unprintable) as failure:
        render_pdf(doc)
    assert failure.value.fields == (
        "the patient's name",
        "the comment on part A",
        "part A's gross description",
    )
    assert all(marker not in str(failure.value) for marker in ("\U00031351", "한숲", "森山"))


def test_an_actual_captured_renderer_warning_is_redacted_and_an_application_warning_survives(
    renderer, tmp_path
):
    empty = tmp_path / "fonts"
    empty.mkdir()
    config = tmp_path / "fonts.conf"
    config.write_text(
        f"<fontconfig><dir>{escape(str(empty))}</dir>"
        f"<cachedir>{escape(str(tmp_path / 'cache'))}</cachedir></fontconfig>"
    )
    # Warnings are routed through py.warnings before the application starts: the renderer is
    # imported at the start (core.apps), and that import is where FontConfig's warning is raised.
    child = child_process(
        """
        import io, json, logging, warnings
        logging.captureWarnings(True)
        warnings.simplefilter("always")
        library = io.StringIO()
        logging.getLogger("py.warnings").addHandler(logging.StreamHandler(library))
        import django
        django.setup()
        from core import pdf
        root = io.StringIO()
        logging.getLogger().addHandler(logging.StreamHandler(root))
        data = pdf.render_document("<p>Invented report.</p>")
        warnings.warn("Independent application warning", UserWarning)
        message = "No fonts configured in FontConfig."
        print(json.dumps({
            "written": data.startswith(b"%PDF-"),
            "application_warning": "Independent application warning" in root.getvalue(),
            "redacted": "renderer message: font" in library.getvalue(),
            "raw_in_root": message in root.getvalue(),
            "raw_in_warning_handler": message in library.getvalue(),
        }))
        """,
        FONTCONFIG_FILE=str(config),
        XDG_CACHE_HOME=str(tmp_path),
    )
    got = json.loads(child.stdout.splitlines()[-1])
    assert got["written"] and got["application_warning"] and got["redacted"], got
    assert not got["raw_in_root"] and not got["raw_in_warning_handler"], got
    # Nor in the application's console log (standard output) or anywhere else the process wrote.
    assert "No fonts configured in FontConfig." not in child.stdout + child.stderr


# Use fresh process imports. The two scheduling points leave the real WeasyPrint import,
# Pillow decoder, two report renders and the logo inspection intact. A serialized import
# or a shared decoder lock may delay the second operation until the first has finished.
COLD_IMPORT = """
import builtins, io, json, threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import django
django.setup()
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image, ImageFile
from core import pdf
from core.lab_profile import inspect_logo

local = threading.local()
first_imported, second_imported = threading.Event(), threading.Event()
resume_first, resume_second = threading.Event(), threading.Event()
logo_open, decode_logo = threading.Event(), threading.Event()
real_import, open_image = builtins.__import__, Image.open

def coordinated_import(name, globals=None, locals=None, fromlist=(), level=0):
    module = real_import(name, globals, locals, fromlist, level)
    if name == "weasyprint" and fromlist == ("CSS", "HTML") and not getattr(local, "seen", False):
        local.seen = True
        if local.role == "first":
            first_imported.set()
            resume_first.wait(12)
        elif local.role == "second":
            second_imported.set()
            resume_second.wait(12)
    return module

observed_modes = []
def coordinated_open(*args, **kwargs):
    if getattr(local, "role", None) == "logo":
        logo_open.set()
        decode_logo.wait(12)
        observed_modes.append(ImageFile.LOAD_TRUNCATED_IMAGES)
    return open_image(*args, **kwargs)

def render(role):
    local.role = role
    return pdf.render_document("<p>Invented " + role + " report</p>").startswith(b"%PDF-")

buf = io.BytesIO()
Image.new("RGB", (48, 64), "blue").save(buf, format="PNG")
def inspect():
    local.role = "logo"
    result = inspect_logo(SimpleUploadedFile("invented.png", buf.getvalue()))
    return (result["width"], result["height"])

original = ImageFile.LOAD_TRUNCATED_IMAGES
with (
    patch("builtins.__import__", coordinated_import),
    patch.object(Image, "open", coordinated_open),
):
    with ThreadPoolExecutor(max_workers=3) as pool:
        logo = pool.submit(inspect)
        assert logo_open.wait(5)
        first = pool.submit(render, "first")
        first_imported.wait(2)
        second = pool.submit(render, "second")
        second_imported.wait(1)
        decode_logo.set()
        dimensions = logo.result(8)
        resume_first.set()
        # On a serialized implementation the second importer could hold the import lock
        # before the first finishes writing. Let it go once the first has left its gate.
        try:
            first_pdf = first.result(2)
        except TimeoutError:
            resume_second.set()
            first_pdf = first.result(8)
        resume_second.set()
        second_pdf = second.result(8)
print(json.dumps({
    "reports": [first_pdf, second_pdf], "dimensions": dimensions, "before": original,
    "after": ImageFile.LOAD_TRUNCATED_IMAGES, "during_decode": observed_modes,
}))
"""


@pytest.fixture(scope="module")
def cold_import():
    return child_observations(COLD_IMPORT)


def test_two_successful_first_renders_preserve_the_process_image_mode(renderer, cold_import):
    assert cold_import["reports"] == [True, True]
    assert cold_import["before"] is False
    assert cold_import["after"] == cold_import["before"], cold_import


def test_valid_logo_keeps_strict_decoding_during_the_first_report_renders(renderer, cold_import):
    assert cold_import["dimensions"] == [48, 64]
    assert cold_import["during_decode"] == [False], cold_import
