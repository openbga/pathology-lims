"""PDF rendering with WeasyPrint: HTML in, PDF bytes out, with nothing fetched from outside.

Domain code (what a report or a label says, and how it is laid out) stays in its own app and
passes complete HTML in; this module only turns it into pages and bytes. `render_document` is the
one entry point for a finished PDF; `layout` gives the laid-out pages first, so that a caller can
count them before `write_pdf`.

The renderer loads only the resources it is given, by exact URL, under private URL schemes: the
vendored faces, served as `pdffont:<file>` by `resources()`, and whatever a caller adds to that map
(a logo as `<scheme>:<sha256>`, say). Every other URL is refused, and a refused URL fails the
render: network URLs, `file:` and `data:` alike. No request leaves the server and no file outside
this map is read. Each render keeps its own image cache, so an image is never reused from another
document.

The faces (FACES). Overpass (OFL, static/vendor/overpass-5.3.0: its latin and latin-ext subsets of
one variable face) and, for what it lacks (Greek, Cyrillic, the middle dot), DejaVu Sans regular
and bold (Bitstream Vera licence and public domain, static/vendor/dejavu-2.37), each under a family
name of its own ("Report Overpass", "Report DejaVu Sans"), so no face installed on the host can
answer to it. The document names only these families, with no system or generic family after
them. The same files serve a workstation, continuous integration and the image.

What can be printed is decided from those faces, never from what the renderer says
(`check_printable`): before a render the caller passes every value it prints, by field, and each
character is looked up in the faces' character maps (fontTools), within the ranges each face is
declared for; a family with several weights must hold it in every weight. A character none of them
holds raises `UnprintableText`, which names the fields that hold one, never a value. After a render
every face the PDF embeds must be one of the families served, and none may have drawn a character
as a box; anything else fails it, whatever the host's fonts.

A render fails with `RenderError` instead of printing something other than the document asked for:
when a font file is missing, empty or not a font, or a served font was not loaded, when a served
image cannot be decoded, when the PDF embeds a face it was not given or a box for a character, and
when the PDF is empty or larger than `MAX_PDF_BYTES`. Messages name the resource, never the
document's text, and no library error is kept as their cause.

What reaches a log. The renderer's own log messages (the `weasyprint` and `fontTools` loggers and
their children) can quote the document's text: a missing glyph's message repeats the character.
They are made harmless where they are made, not where they are handled: this module's log record
factory replaces each such record's text and arguments with a code ("font", "glyph", "resource",
"other" or "progress") as the record is created, and drops its exception and stack, so no handler,
wherever it is attached and whatever the logging configuration, receives the library's text. It
counts each code for the render under way on its thread, and a render that heard any logs one line
of codes and counts (`pdf.renderer_messages glyph=2`); a refusal by `check_printable` logs the
number of characters it refused the same way. The libraries' loggers keep their records to
themselves (no propagation). No message decides what can be printed; one about a resource (a
reference the renderer could not follow without fetching, a relative URL with no base) fails the
render, as a refused fetch does.

WeasyPrint needs Pango and HarfBuzz from the operating system (README: Local development; the
Dockerfile installs them). It is imported once, when the application starts (`load_renderer`, from
core.apps), and Pillow's process-wide setting its import changes is put back there; no request
imports it. Where those libraries are missing the application still starts, and a render fails
with a `RenderError` that says so.
"""

import hashlib
import io
import logging
import os
import sys
import tempfile
import threading
import unicodedata
import weakref
from collections import Counter
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

FONT_URL_PREFIX = "pdffont:"
FONT_DIR = Path(settings.BASE_DIR) / "static" / "vendor" / "overpass-5.3.0"
WIDE_FONT_DIR = Path(settings.BASE_DIR) / "static" / "vendor" / "dejavu-2.37"
FONTS = ("overpass-latin-wght-normal.woff2", "overpass-latin-ext-wght-normal.woff2")
WIDE_FONTS = ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf")
LATIN_FAMILY = "Report Overpass"
WIDE_FAMILY = "Report DejaVu Sans"
FAMILIES = (LATIN_FAMILY, WIDE_FAMILY)
# The Overpass subsets' ranges as static/css/app.css gives them (the middle dot, U+00B7, is left to
# the next face there and here).
_LATIN = (
    "U+0000-00B6, U+00B8-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, "
    "U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD"
)
_LATIN_EXT = (
    "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, "
    "U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, "
    "U+A720-A7FF"
)


@dataclass(frozen=True)
class Face:
    """A face every document may load: its file (and URL after the prefix), the family it answers
    to, its weight (None: a variable face, every weight), its declared ranges (None: all of it)."""

    file: str
    family: str
    weight: int | None
    ranges: str | None
    content_type: str
    format: str

    @property
    def url(self):
        return f"{FONT_URL_PREFIX}{self.file}"

    def path(self):
        # Read when used, so a test can point the directories elsewhere.
        return (FONT_DIR if self.family == LATIN_FAMILY else WIDE_FONT_DIR) / self.file


FACES = (
    Face(FONTS[0], LATIN_FAMILY, None, _LATIN, "font/woff2", "woff2"),
    Face(FONTS[1], LATIN_FAMILY, None, _LATIN_EXT, "font/woff2", "woff2"),
    Face(WIDE_FONTS[0], WIDE_FAMILY, 400, None, "font/ttf", "truetype"),
    Face(WIDE_FONTS[1], WIDE_FAMILY, 700, None, "font/ttf", "truetype"),
)


def _face_rule(face):
    weight = f" font-weight: {face.weight};" if face.weight else ""
    ranges = f" unicode-range: {face.ranges};" if face.ranges else ""
    return (
        f'@font-face {{ font-family: "{face.family}"; src: url("{face.url}") '
        f'format("{face.format}");{weight}{ranges} }}\n'
    )


# Added to every render below the document's own styles (user origin): the faces, and their
# families as the only ones the document names.
BASE_STYLESHEET = "".join(_face_rule(face) for face in FACES) + (
    f'html {{ font-family: "{LATIN_FAMILY}", "{WIDE_FAMILY}"; }}\n'
)
MAX_PDF_BYTES = 10 * 1024 * 1024
# Schemes a URL in an `allowed` map may not use: a served resource never looks like a fetch.
PUBLIC_SCHEMES = {"http", "https", "ftp", "file", "data"}

# The fonts each FontConfiguration has loaded: one shared by several layouts loads a face once.
_loaded_fonts = weakref.WeakKeyDictionary()


class RenderError(Exception):
    """The document could not be rendered as asked; nothing should be stored or sent."""


class UnprintableText(RenderError):
    """Values of the document hold characters none of the served faces has: they would print as a
    box, or in a face the document was not given. `fields` names the values that hold one, in the
    order the caller gave them; neither it nor the message holds a value."""

    def __init__(self, fields):
        self.fields = tuple(fields)
        count = len(self.fields)
        super().__init__(
            f"The PDF could not be rendered: {count} of its value{'s' * (count != 1)} hold a "
            "character none of its fonts has."
        )


# WeasyPrint's names, imported once when the application starts (load_renderer, from
# core.apps.CoreConfig.ready()), or the error that import raised.
_RENDERER = None
_RENDERER_ERROR = None
_LOADING = threading.Lock()
NOT_AVAILABLE = (
    "PDF rendering is not available on this server: WeasyPrint or the system libraries it needs "
    "(Pango, HarfBuzz) are not installed."
)


@contextmanager
def _silenced():
    """Capture everything written to the process's standard output and standard error, by Python
    or by a native library writing to file descriptors 1 and 2, and drop it. The renderer's
    import prints an installation notice where the native libraries are missing; it happens as
    the application starts, so without this it would land in front of what a command writes for
    a program to read (`manage.py dumpdata > file`)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except AttributeError, OSError, ValueError:
            pass
    with tempfile.TemporaryFile() as sink:
        saved = []
        try:
            for descriptor in (1, 2):
                try:
                    copy = os.dup(descriptor)
                except OSError:  # not open in this process
                    continue
                saved.append((descriptor, copy))
                os.dup2(sink.fileno(), descriptor)
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                yield
        finally:
            for descriptor, copy in saved:
                os.dup2(copy, descriptor)
                os.close(copy)


def load_renderer():
    """Import WeasyPrint once, when the application starts (core.apps), before anything is served.
        Its import sets Pillow's process-wide tolerance of truncated images; the setting is put back
        as Pillow ships it here, under a lock, so no request ever imports the renderer, and a second
        caller waits for the first instead of importing. Where the libraries are missing the error is
        kept, and the first render raises it as a RenderError; the start does not fail. The import
    writes nothing to standard output or standard error (_silenced)."""
    global _RENDERER, _RENDERER_ERROR
    with _LOADING:
        if _RENDERER is not None or _RENDERER_ERROR is not None:
            return
        _hold_records()  # it parses its own stylesheets as it is imported
        from PIL import ImageFile

        tolerant = ImageFile.LOAD_TRUNCATED_IMAGES
        try:
            # Nothing the import writes reaches the process's output, whether it succeeds or not.
            with _silenced():
                from weasyprint import CSS, HTML
                from weasyprint.text.fonts import FontConfiguration
                from weasyprint.urls import FatalURLFetchingError, URLFetcher, URLFetcherResponse
        except (ImportError, OSError) as exc:
            _RENDERER_ERROR = exc
        else:
            _RENDERER = (
                CSS,
                HTML,
                FontConfiguration,
                FatalURLFetchingError,
                URLFetcher,
                URLFetcherResponse,
            )
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = tolerant


def renderer_error():
    """The error the renderer's import raised at the start, or None when it is available."""
    if _RENDERER is None and _RENDERER_ERROR is None:
        load_renderer()
    return _RENDERER_ERROR


def _weasyprint():
    """The WeasyPrint names this module uses, as load_renderer imported them at the start (a
    process that started without the application loads them here, under the same lock)."""
    if _RENDERER is None and _RENDERER_ERROR is None:
        load_renderer()
    if _RENDERER is None:
        raise RenderError(NOT_AVAILABLE) from _RENDERER_ERROR
    return _RENDERER


def resources():
    """{url: (bytes, content type)}: the faces every document may load (FACES). A missing, empty or
    unreadable font file fails here, before anything is rendered."""
    try:
        served = {face.url: (face.path().read_bytes(), face.content_type) for face in FACES}
    except OSError as exc:
        raise RenderError(
            f"The PDF fonts are not installed ({FONT_DIR}, {WIDE_FONT_DIR})."
        ) from exc
    _check_fonts(served)
    return served


def _check_fonts(allowed):
    """Refuse a font resource with no bytes, or bytes that are no font: a face that cannot load is
    no face."""
    for url, (data, kind) in sorted(allowed.items()):
        if kind.startswith("font/"):
            if not data:
                raise RenderError(f"A PDF font has no data: {url}")
            try:
                _character_map(hashlib.sha256(data).hexdigest(), data)
            except Exception:  # fontTools' errors vary with the damage
                raise RenderError(f"A PDF font cannot be read: {url}") from None


# --- What can be printed (the module docstring) --------------------------------------------------


@cache
def _character_map(digest, data):
    """The code points a font's character map holds (fontTools), once per font's bytes."""
    from fontTools.ttLib import TTFont

    return frozenset(TTFont(io.BytesIO(data), lazy=True).getBestCmap())


def _ranges(text):
    """The code points of a CSS unicode-range ("U+0000-00B6, U+0131"), as (first, last) pairs."""
    pairs = []
    for item in text.split(","):
        first, _, last = item.strip().removeprefix("U+").partition("-")
        pairs.append((int(first, 16), int(last or first, 16)))
    return pairs


def _in_ranges(points, ranges):
    return frozenset(
        point for point in points if any(first <= point <= last for first, last in ranges)
    )


def printable(allowed=None):
    """The code points the served faces print: per family, those every weight of it holds within
    the ranges its faces are declared for; then any family's. `allowed` defaults to resources()."""
    allowed = resources() if allowed is None else allowed
    by_family = {}
    for face in FACES:
        data = allowed[face.url][0]
        points = _character_map(hashlib.sha256(data).hexdigest(), data)
        if face.ranges:
            points = _in_ranges(points, _ranges(face.ranges))
        weights = by_family.setdefault(face.family, {})
        weights[face.weight] = weights.get(face.weight, frozenset()) | points
    covered = frozenset()
    for weights in by_family.values():
        covered |= frozenset.intersection(*weights.values())
    return covered


def _needs_a_glyph(character):
    # Line breaks and tabs are laid out, never drawn.
    return unicodedata.category(character) != "Cc"


def check_printable(fields, allowed=None):
    """Refuse values the served faces cannot print: `fields` is (label, text) for every value the
    document prints, the label naming the field (never its value). Raises UnprintableText naming
    the fields that hold a character no face has, in their order; logs only how many characters."""
    covered = printable(allowed)
    refused, characters = [], set()
    for label, text in fields:
        missing = {char for char in text or "" if _needs_a_glyph(char) and ord(char) not in covered}
        if missing:
            characters |= missing
            if label not in refused:
                refused.append(label)
    if refused:
        logger.warning("pdf.renderer_messages glyph=%d", len(characters))
        raise UnprintableText(refused)


def _fetcher(allowed, served):
    """A WeasyPrint URL fetcher that serves `allowed` by exact URL, records each URL it serves in
    `served` and refuses everything else. A refusal stops the render (`fail_on_errors`)."""
    *_, URLFetcher, URLFetcherResponse = _weasyprint()

    class PrivateFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            if url not in allowed:
                raise ValueError("not one of the resources the document was given")
            data, content_type = allowed[url]
            served.add(url)
            return URLFetcherResponse(url, data, {"Content-Type": content_type})

    return PrivateFetcher(allowed_protocols=(), fail_on_errors=True)


# --- The renderer's messages (the module docstring: what reaches a log) ---------------------

LIBRARIES = ("weasyprint", "fontTools")
# The libraries' loggers and the least level each hands on: WeasyPrint reports a font it cannot load
# at DEBUG before its WARNING; its progress steps are no message; fontTools logs every table it
# reads and writes at DEBUG and INFO, its problems from WARNING.
LIBRARY_LEVELS = {
    "weasyprint": logging.DEBUG,
    "weasyprint.progress": logging.WARNING,
    "fontTools": logging.WARNING,
}
_GLYPH_WORDS = ("notdef", "glyph")
_FONT_WORDS = ("font", "subset", "emoji", "harfbuzz")
_RESOURCE_WORDS = ("url", "image", "stylesheet", "resource", "fetch", "load")
_LOCAL = threading.local()


def _is_library(name):
    return any(name == library or name.startswith(f"{library}.") for library in LIBRARIES)


def _code_of(record):
    """A library record's code from its template and level, never from its formatted text."""
    template = record.msg.lower() if isinstance(record.msg, str) else ""
    if record.name.split(".", 1)[0] == "fontTools":
        return "font" if record.levelno >= logging.WARNING else "progress"
    if record.name.startswith("weasyprint.progress"):
        return "progress"
    if any(word in template for word in _GLYPH_WORDS):
        return "glyph"
    if any(word in template for word in _FONT_WORDS):
        return "font"
    if record.levelno >= logging.ERROR or any(word in template for word in _RESOURCE_WORDS):
        return "resource"  # WeasyPrint's errors are unreachable or unusable resources
    return "other" if record.levelno >= logging.WARNING else "progress"


def _from_a_library(record):
    """Whether `record` carries a library's text: its own loggers, or a Python warning raised in
    its code (logging.captureWarnings)."""
    if _is_library(record.name):
        return True
    if record.name == "py.warnings":
        # The warning's text, wherever the logging module put it: in the message (Python 3.14
        # logs the formatted warning as the message) or in its arguments.
        args = record.args if isinstance(record.args, tuple) else (record.args,)
        text = " ".join(str(part) for part in (record.msg, *args))
        return any(f"/{library}/" in text or f"\\{library}\\" in text for library in LIBRARIES)
    return False


class _HarmlessRecords:
    """The log record factory: the one in force before it, with every library record made harmless
    as it is created (the module docstring) and its code counted for the render under way."""

    def __init__(self, previous):
        self.previous = previous

    def __call__(self, *args, **kwargs):
        record = self.previous(*args, **kwargs)
        if getattr(record, "pdf_harmless", False) or not _from_a_library(record):
            return record
        code = _code_of(record)
        renders = getattr(_LOCAL, "renders", None)
        if renders and code != "progress":
            renders[-1][code] += 1
        record.msg = f"renderer message: {code}"
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        record.pdf_harmless = True
        return record


def _hold_records():
    """Install the record factory (again, should another have replaced it since) and keep the
    libraries' records out of the application's log. Asserted at every render."""
    factory = logging.getLogRecordFactory()
    if not isinstance(factory, _HarmlessRecords):
        logging.setLogRecordFactory(_HarmlessRecords(factory))
    for name, level in LIBRARY_LEVELS.items():
        library = logging.getLogger(name)
        library.setLevel(level)
        if name != "weasyprint.progress":
            library.propagate = False


_hold_records()


def _report(heard):
    """One log line of codes and counts for what the renderer said, never its text."""
    if heard:
        summary = " ".join(f"{code}={heard[code]}" for code in sorted(heard))
        logger.info("pdf.renderer_messages %s", summary)


@contextmanager
def _failing_on_errors():
    """Turn anything WeasyPrint raises into a RenderError that names neither the document's text
    nor the library's message; count what it says (codes only)."""
    *_, FatalURLFetchingError, _, _ = _weasyprint()
    _hold_records()
    heard = Counter()
    renders = getattr(_LOCAL, "renders", None)
    if renders is None:
        renders = _LOCAL.renders = []
    renders.append(heard)
    try:
        yield
    except RenderError:
        raise
    except FatalURLFetchingError:
        # Its message repeats the URL and the fetcher's answer: neither is said again.
        raise RenderError(
            "The PDF asked for a URL that is not one of the resources the document was given."
        ) from None
    except Exception as exc:
        # An exception's text can quote the document (a character it could not encode, say).
        raise RenderError(f"The PDF could not be rendered: {exc.__class__.__name__}") from None
    finally:
        renders.remove(heard)
        _report(heard)
    if heard["resource"]:
        # A reference the renderer could not follow without fetching (a relative URL with no
        # base, say): what it asked for is not in the document.
        raise RenderError("The PDF could not be rendered: a resource it names was not given.")


def _check_embedded(document):
    """Every face the written PDF embeds is one of the families served, and none drew a character
    as a box (WeasyPrint keeps the faces it embedded, and in each the characters it had no glyph
    for, on the document)."""
    for font in (getattr(document, "fonts", None) or {}).values():
        if getattr(font, "family", None) not in FAMILIES:
            raise RenderError("The PDF embeds a face it was not given.")
        if getattr(font, "missing", None):
            raise RenderError("The PDF drew a character as a box: no glyph for it.")


def layout(html, *, allowed=None, font_config=None):
    """The WeasyPrint document for `html` laid out in pages, loading only `allowed` ({url:
    (bytes, content type)}, by default `resources()`; a caller adding its own starts from
    `resources()`). `allowed` and `font_config` may be shared by several layouts of one
    document."""
    CSS, HTML, FontConfiguration, *_ = _weasyprint()
    allowed = resources() if allowed is None else allowed
    public = sorted(url for url in allowed if url.split(":", 1)[0].lower() in PUBLIC_SCHEMES)
    if public:
        raise RenderError(f"A PDF resource must be served under a private scheme: {public[0]}")
    _check_fonts(allowed)
    fonts = FontConfiguration() if font_config is None else font_config
    served = set()
    images = {}  # this render's image cache: URL -> decoded image, or None when it gave up
    with _failing_on_errors():
        fetcher = _fetcher(allowed, served)
        base = CSS(string=BASE_STYLESHEET, url_fetcher=fetcher, font_config=fonts)
        document = HTML(string=html, base_url=None, url_fetcher=fetcher).render(
            stylesheets=[base], font_config=fonts, cache=images
        )
    font_urls = {url for url, (_, kind) in allowed.items() if kind.startswith("font/")}
    loaded = _loaded_fonts.setdefault(fonts, set())
    loaded |= served & font_urls
    if missing := sorted(font_urls - loaded):
        raise RenderError(f"A PDF font was not loaded: {missing[0]}")
    for url in sorted(served):
        if allowed[url][1].startswith("image/") and images.get(url) is None:
            raise RenderError(f"A PDF image could not be decoded: {url}")
    return document


def write_pdf(document):
    """The PDF bytes of a laid-out `document`, within `MAX_PDF_BYTES`, embedding only the faces
    served (`_check_embedded`)."""
    with _failing_on_errors():
        pdf = document.write_pdf()
    _check_embedded(document)
    if not pdf or not pdf.startswith(b"%PDF-"):
        raise RenderError("The renderer did not produce a PDF.")
    if len(pdf) > MAX_PDF_BYTES:
        raise RenderError(f"The PDF is larger than {MAX_PDF_BYTES // (1024 * 1024)} MiB.")
    return pdf


def render_document(html, *, allowed=None, font_config=None):
    """The PDF bytes of `html`, loading only `allowed` (see `layout`)."""
    return write_pdf(layout(html, allowed=allowed, font_config=font_config))
