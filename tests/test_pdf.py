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
    # The application imported the renderer at its start (core.apps): only its outcome is read.
    error = pdf.renderer_error()
    if error is not None:
        if os.environ.get("REQUIRE_WEASYPRINT") == "1":
            raise error
        pytest.skip(f"WeasyPrint system libraries unavailable: {str(error)[:80]}")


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
    # The start kept the import's error (core.apps): the render says so.
    monkeypatch.setattr(pdf, "_RENDERER", None)
    monkeypatch.setattr(pdf, "_RENDERER_ERROR", OSError("no library"))
    with pytest.raises(pdf.RenderError, match="not available on this server"):
        pdf.render_document("<p>x</p>")


def run_child(code):
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings"}
    return subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=env, check=True, capture_output=True, text=True
    )


def test_the_application_imports_the_renderer_once_at_its_start(renderer):
    """Imported before anything is served, with Pillow's process-wide setting as Pillow ships it
    (WeasyPrint's import sets it): no request imports the renderer."""
    code = (
        "import sys, django; from PIL import ImageFile; shipped = ImageFile.LOAD_TRUNCATED_IMAGES; "
        "django.setup(); assert 'weasyprint' in sys.modules; "
        "assert ImageFile.LOAD_TRUNCATED_IMAGES is shipped is False; "
        "from core import pdf; assert pdf.renderer_error() is None; print('ok')"
    )
    assert run_child(code).stdout.strip().endswith("ok")


def test_the_application_starts_where_the_libraries_are_missing():
    code = (
        "import sys; sys.modules['weasyprint'] = None; import django; django.setup(); "
        "from core import pdf; assert pdf.renderer_error() is not None\n"
        "try:\n    pdf.render_document('<p>x</p>')\n"
        "except pdf.RenderError as exc:\n"
        "    print('refused' if 'not available' in str(exc) else exc)"
    )
    assert run_child(code).stdout.strip().endswith("refused")


def test_a_second_caller_waits_for_the_one_import(monkeypatch):
    """load_renderer imports under its lock and only once, however many callers ask at once."""
    import threading

    imports = []
    hold = pdf._hold_records
    monkeypatch.setattr(pdf, "_RENDERER", None)
    monkeypatch.setattr(pdf, "_RENDERER_ERROR", None)
    # Called in load_renderer only on the way to importing.
    monkeypatch.setattr(pdf, "_hold_records", lambda: (imports.append(1), hold()))
    threads = [threading.Thread(target=pdf.load_renderer) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert imports == [1] and pdf._RENDERER is not None


# --- The renderer's messages and the faces (review rounds 1 and 2 of sign-out, SO01) -----------


class Listening:
    """A document whose write emits the given records on the renderer's loggers, as WeasyPrint and
    fontTools do while they write, then returns a PDF; it embeds `fonts` (WeasyPrint's
    Document.fonts)."""

    def __init__(self, *records, fonts=None):
        self.records = records
        self.fonts = fonts or {}

    def write_pdf(self):
        import logging

        for name, level, template, args in self.records:
            logging.getLogger(name).log(level, template, *args)
        return b"%PDF-1.7\n"


class Face:
    """A face as WeasyPrint keeps it on the document it wrote."""

    def __init__(self, family, missing=None):
        self.family = family
        self.missing = missing or {}


@pytest.fixture
def application_log():
    """What reaches the application's log (the root logger's handlers) while the test runs."""
    import logging

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    root.addHandler(handler)
    previous = root.level
    root.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(previous)


@pytest.fixture
def library_handler():
    """A handler an application attaches to the renderer's own logger, at every level."""
    import logging

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter("%(name)s %(message)s %(exc_text)s"))
    library = logging.getLogger("weasyprint")
    library.addHandler(handler)
    try:
        yield stream
    finally:
        library.removeHandler(handler)


PRIVATE = "Zz-synthetic-private-text"
GLYPH = '.notdef glyph rendered for Unicode string unsupported by fonts: "%s" (U+%04X)'


@pytest.mark.parametrize(
    ("name", "level", "template"),
    [
        ("weasyprint", 10, "Failed to load font at %r"),
        ("weasyprint", 30, "Font-face %r cannot be loaded"),
        ("weasyprint.layout", 30, "Unknown %s"),
        ("fontTools.subset", 30, "glyph %r not in the font"),
    ],
    ids=["font-debug", "font-face", "child-logger", "fonttools"],
)
def test_a_library_message_decides_nothing_and_no_handler_receives_its_text(
    renderer, application_log, library_handler, name, level, template
):
    args = (PRIVATE,) * template.count("%")
    assert pdf.write_pdf(Listening((name, level, template, args))).startswith(b"%PDF-")
    assert PRIVATE not in application_log.getvalue()
    assert PRIVATE not in library_handler.getvalue()
    assert "pdf.renderer_messages" in application_log.getvalue()


def test_a_message_about_a_resource_fails_the_render_without_its_text(
    renderer, application_log, library_handler
):
    document = Listening(("weasyprint", 40, "Failed to load stylesheet at %s", (PRIVATE,)))
    with pytest.raises(pdf.RenderError, match="a resource it names") as refused:
        pdf.write_pdf(document)
    for heard in (str(refused.value), application_log.getvalue(), library_handler.getvalue()):
        assert PRIVATE not in heard


def test_a_missing_glyph_message_names_no_character_anywhere(
    renderer, application_log, library_handler
):
    document = Listening(("weasyprint", 30, GLYPH, ("山", 0x5C71)))
    assert pdf.write_pdf(document).startswith(b"%PDF-")  # the faces decide, not the message
    for heard in (application_log.getvalue(), library_handler.getvalue()):
        assert "山" not in heard and "5C71" not in heard
    assert "pdf.renderer_messages glyph=1" in application_log.getvalue()
    assert "renderer message: glyph" in library_handler.getvalue()


def test_a_record_is_harmless_whatever_the_logging_configuration(renderer, library_handler):
    import logging
    import logging.config

    from config.logging import LOGGING

    logging.config.dictConfig(LOGGING)  # a configuration loaded again after the first render
    previous = logging.getLogRecordFactory()
    logging.setLogRecordFactory(logging.LogRecord)  # another factory installed meanwhile
    try:
        logging.getLogger("weasyprint").warning(GLYPH, "山", 0x5C71)  # before any render
        assert "山" in library_handler.getvalue()  # nothing holds it without the helper
        library_handler.truncate(0)
        library_handler.seek(0)
        pdf.write_pdf(Listening(("weasyprint", 30, GLYPH, ("森", 0x68EE))))
        try:
            raise ValueError(PRIVATE)
        except ValueError:
            logging.getLogger("weasyprint.text").exception("Failed %s", PRIVATE)
        heard = library_handler.getvalue()
        assert "森" not in heard and PRIVATE not in heard
    finally:
        logging.setLogRecordFactory(previous)


@pytest.mark.parametrize("where", ["args", "msg"])
def test_a_python_warning_from_the_renderer_carries_no_text(renderer, where):
    import logging

    text = f"/site-packages/weasyprint/x.py:1: UserWarning: {PRIVATE}"
    msg, args = ("%s", (text,)) if where == "args" else (text, ())
    record = logging.getLogRecordFactory()("py.warnings", 30, "x.py", 1, msg, args, None)
    assert PRIVATE not in record.getMessage()


def test_an_application_warning_keeps_its_text(renderer):
    import logging

    text = f"/srv/app/reports/x.py:1: UserWarning: {PRIVATE}"
    record = logging.getLogRecordFactory()("py.warnings", 30, "x.py", 1, text, (), None)
    assert PRIVATE in record.getMessage()


def test_another_warning_is_counted_but_not_a_failure(renderer, application_log):
    ignored = ("weasyprint", 30, "Ignored `%s` at %d:%d, invalid value.", (PRIVATE, 1, 2))
    document = Listening(ignored)
    assert pdf.write_pdf(document).startswith(b"%PDF-")
    assert "pdf.renderer_messages other=1" in application_log.getvalue()
    assert PRIVATE not in application_log.getvalue()


def test_the_libraries_progress_and_table_traces_are_neither_failures_nor_logged(
    renderer, application_log
):
    document = Listening(
        ("weasyprint.progress", 20, "Step 1 - Fetching and parsing HTML - %s", (PRIVATE,)),
        ("fontTools.ttLib.ttFont", 10, "Reading '%s' table from disk", (PRIVATE,)),
        ("fontTools.varLib.instancer", 20, "Instantiating glyf/gvar tables", ()),
    )
    assert pdf.write_pdf(document).startswith(b"%PDF-")
    assert application_log.getvalue() == ""


def test_a_library_message_outside_a_render_never_reaches_the_log(renderer, application_log):
    import logging
    import threading

    pdf.render_document("<p>Example</p>")
    logging.getLogger("weasyprint").warning("Font-face %r cannot be loaded", PRIVATE)
    worker = threading.Thread(
        target=lambda: logging.getLogger("fontTools").error("Could not read %r", PRIVATE)
    )
    worker.start()
    worker.join()
    assert PRIVATE not in application_log.getvalue()


def test_a_renderer_exception_says_nothing_of_its_text(renderer):
    class Failing:
        def write_pdf(self):
            raise UnicodeEncodeError("ascii", PRIVATE, 0, 1, "cannot encode")

    with pytest.raises(pdf.RenderError) as refused:
        pdf.write_pdf(Failing())
    assert PRIVATE not in str(refused.value) and refused.value.__cause__ is None
    assert refused.value.__suppress_context__


@pytest.mark.parametrize(
    ("fonts", "said"),
    [
        ({1: Face("Report Overpass"), 2: Face(".LastResort")}, "a face it was not given"),
        ({1: Face("Verdana")}, "a face it was not given"),
        ({1: Face("Report DejaVu Sans", missing={0x5C71: 9000})}, "as a box"),
    ],
    ids=["placeholder", "host-face", "box"],
)
def test_a_pdf_that_embeds_another_face_or_a_box_fails(renderer, fonts, said):
    with pytest.raises(pdf.RenderError, match=said) as refused:
        pdf.write_pdf(Listening(fonts=fonts))
    assert "5C71" not in str(refused.value)


def test_a_real_render_embeds_only_the_served_families(renderer):
    document = pdf.layout(
        "<p>Example &middot; <b>Ελληνικά</b> Кириллица Žluť</p>"
        "<p style='font-weight: 700'>Bold Ж</p>"
    )
    pdf.write_pdf(document)
    assert {font.family for font in document.fonts.values()} <= set(pdf.FAMILIES)


def test_the_document_names_only_the_served_families():
    assert "sans-serif" not in pdf.BASE_STYLESHEET and "serif" not in pdf.BASE_STYLESHEET
    assert (
        'html { font-family: "Report Overpass", "Report Overpass Ext", "Report DejaVu Sans"; }\n'
        in pdf.BASE_STYLESHEET
    )
    urls = {face.url for face in pdf.FACES}
    assert urls == set(pdf.resources())


@pytest.mark.parametrize(
    ("text", "printable"),
    [
        ("Žluťoučký kůň, façade, Øre, Œuvre", True),
        ("Ελληνικά", True),
        ("Кириллица", True),
        ("5 µm · 2 °C – ±3", True),
        ("line one\nline two\ttabbed", True),
        ("森山", False),
        ("한숲", False),
        ("\U00031350", False),
        ("\ue000", False),
    ],
)
def test_what_prints_is_decided_from_the_list_and_the_faces(text, printable):
    covered = pdf.printable()
    assert all(ord(char) in covered or char in "\n\t" for char in text) is printable
    if printable:
        pdf.check_printable([("the field", text)])
    else:
        with pytest.raises(pdf.UnprintableText) as refused:
            pdf.check_printable([("the field", text)])
        assert refused.value.fields == ("the field",)
        assert text not in str(refused.value)


def test_a_refusal_names_each_field_once_in_order_and_logs_a_count(caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="core.pdf"):
        with pytest.raises(pdf.UnprintableText) as refused:
            pdf.check_printable(
                [("first", "Example"), ("second", "森"), ("third", "Fine"), ("fourth", "山森")]
            )
    assert refused.value.fields == ("second", "fourth")
    assert caplog.messages == ["pdf.renderer_messages glyph=2"]


def test_a_character_of_one_weight_only_does_not_print():
    """A family of several weights prints a character only where every weight holds it."""
    from fontTools.ttLib import TTFont

    regular, bold = (
        set(TTFont(pdf.WIDE_FONT_DIR / name, lazy=True).getBestCmap()) for name in pdf.WIDE_FONTS
    )
    only_one = sorted((regular ^ bold) - pdf.printable())
    assert only_one and not set(only_one) & pdf.printable()


def test_an_empty_font_file_fails_before_anything_is_rendered(monkeypatch, tmp_path):
    for name in pdf.FONTS:
        (tmp_path / name).write_bytes(b"" if name == pdf.FONTS[-1] else b"wOF2")
    monkeypatch.setattr(pdf, "FONT_DIR", tmp_path)
    with pytest.raises(pdf.RenderError, match="font has no data"):
        pdf.resources()


def test_a_served_font_that_is_not_a_font_fails(renderer):
    allowed = pdf.resources()
    allowed[pdf.FONT_URL_PREFIX + pdf.FONTS[0]] = (b"not a font at all", "font/woff2")
    with pytest.raises(pdf.RenderError, match="cannot be read"):
        pdf.render_document("<p>Example</p>", allowed=allowed)


def test_the_faces_are_the_vendored_files():
    """The same files on a workstation, in CI and in the image: static/vendor, with their
    licences beside them."""
    for face in pdf.FACES:
        assert face.path().is_file() and face.path().stat().st_size > 10_000
    assert (pdf.FONT_DIR / "OFL.txt").is_file()
    assert "Bitstream Vera" in (pdf.WIDE_FONT_DIR / "LICENSE").read_text()


def test_rendering_leaves_pillows_process_setting_as_found(renderer):
    from PIL import ImageFile

    before = ImageFile.LOAD_TRUNCATED_IMAGES
    pdf.render_document("<p>Example</p>")
    assert ImageFile.LOAD_TRUNCATED_IMAGES is before
