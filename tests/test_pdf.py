"""PDF rendering (core.pdf): only the resources a document is given are loaded, and a render that
cannot print what it was asked to fails.

Tests marked with the `renderer` fixture need WeasyPrint's system libraries (Pango, HarfBuzz) and
skip where they are missing, unless REQUIRE_WEASYPRINT=1 (continuous integration, the container),
where they fail instead. On macOS with Homebrew, run the interpreter directly so the library path
is kept: `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib REQUIRE_WEASYPRINT=1 .venv/bin/python -m
pytest tests/test_pdf.py`.
"""

import io
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from core import pdf

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def renderer():
    try:
        import weasyprint  # noqa: F401
    except OSError as exc:
        if os.environ.get("REQUIRE_WEASYPRINT") == "1":
            raise
        pytest.skip(f"WeasyPrint system libraries unavailable: {str(exc)[:80]}")


@pytest.fixture
def connections(monkeypatch):
    """Every network connection a test attempts (each is refused), so it can assert none was."""
    attempts = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise OSError("tests make no network connections")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", lambda self, *args: refuse(*args))
    return attempts


def png():
    out = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(out, format="PNG")
    return out.getvalue()


def test_a_document_renders_to_pdf_bytes(renderer, connections):
    document = pdf.render_document("<h1>Synthetic case S26-00001</h1><p><b>Example</b> text</p>")
    assert document.startswith(b"%PDF-")
    assert not connections


def test_a_resource_it_is_given_is_served(renderer):
    allowed = {**pdf.resources(), "pdflogo:example": (png(), "image/png")}
    html = '<p>Example Pathology Laboratory</p><img src="pdflogo:example" alt="Logo">'
    assert pdf.render_document(html, allowed=allowed).startswith(b"%PDF-")


@pytest.mark.parametrize(
    "html",
    [
        '<img src="https://example.invalid/logo.png" alt="">',
        '<link rel="stylesheet" href="https://example.invalid/report.css"><p>x</p>',
        '<style>@import url("http://example.invalid/report.css");</style><p>x</p>',
        '<div style="background: url(http://example.invalid/b.png)">x</div>',
        "<style>@font-face { font-family: Remote; src: url(https://example.invalid/f.woff2) }"
        '</style><p style="font-family: Remote">x</p>',
    ],
    ids=["image", "stylesheet", "import", "background", "font"],
)
def test_an_outside_url_is_refused_without_a_connection(renderer, connections, html):
    with pytest.raises(pdf.RenderError, match="not one of the resources"):
        pdf.render_document(html)
    assert not connections


def test_a_file_url_is_refused(renderer, tmp_path):
    image = tmp_path / "logo.png"
    image.write_bytes(png())
    with pytest.raises(pdf.RenderError, match="not one of the resources"):
        pdf.render_document(f'<img src="{image.as_uri()}" alt="">')


def test_a_data_url_is_refused(renderer):
    with pytest.raises(pdf.RenderError, match="not one of the resources"):
        pdf.render_document('<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="">')


@pytest.mark.parametrize(
    "html",
    ['<img src="pdflogo:absent" alt="">', '<img src="logo.png" alt="">'],
    ids=["not given", "relative"],
)
def test_a_missing_resource_fails(renderer, html):
    with pytest.raises(pdf.RenderError):
        pdf.render_document(html)


def test_an_image_that_cannot_be_decoded_fails(renderer):
    allowed = {**pdf.resources(), "pdflogo:broken": (b"not an image", "image/png")}
    with pytest.raises(pdf.RenderError):
        pdf.render_document('<img src="pdflogo:broken" alt="">', allowed=allowed)


def test_a_resource_under_a_public_scheme_is_refused(renderer):
    allowed = {**pdf.resources(), "https://example.invalid/logo.png": (png(), "image/png")}
    with pytest.raises(pdf.RenderError, match="private scheme"):
        pdf.render_document("<p>x</p>", allowed=allowed)


def test_a_missing_font_file_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(pdf, "FONT_DIR", tmp_path)
    with pytest.raises(pdf.RenderError, match="fonts are not installed"):
        pdf.resources()


def test_a_font_that_was_not_loaded_fails(renderer):
    fonts = pdf.resources()
    allowed = {**fonts, "pdffont:undeclared.woff2": next(iter(fonts.values()))}
    with pytest.raises(pdf.RenderError, match="font was not loaded"):
        pdf.render_document("<p>x</p>", allowed=allowed)


def test_layouts_sharing_fonts_load_them_once(renderer):
    from weasyprint.text.fonts import FontConfiguration

    allowed, fonts = pdf.resources(), FontConfiguration()
    first = pdf.layout("<p>Block A1</p>", allowed=allowed, font_config=fonts)
    second = pdf.layout("<p>Block A2</p>", allowed=allowed, font_config=fonts)
    assert len(first.pages) == len(second.pages) == 1
    assert pdf.write_pdf(second).startswith(b"%PDF-")


def test_a_pdf_over_the_size_limit_fails(renderer, monkeypatch):
    monkeypatch.setattr(pdf, "MAX_PDF_BYTES", 1024)
    with pytest.raises(pdf.RenderError, match="larger than"):
        pdf.render_document("<p>x</p>")


def test_missing_libraries_fail_the_render_with_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "weasyprint", None)  # the import then fails
    with pytest.raises(pdf.RenderError, match="not available on this server"):
        pdf.render_document("<p>x</p>")


def test_the_application_starts_without_importing_weasyprint():
    code = (
        "import sys, django; django.setup(); import core.pdf; "
        "assert 'weasyprint' not in sys.modules"
    )
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings"}
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)
