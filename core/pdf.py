"""PDF rendering with WeasyPrint: HTML in, PDF bytes out, with nothing fetched from outside.

Domain code (what a report or a label says, and how it is laid out) stays in its own app and
passes complete HTML in; this module only turns it into pages and bytes. `render_document` is the
one entry point for a finished PDF; `layout` gives the laid-out pages first, so that a caller can
count them before `write_pdf`.

The renderer loads only the resources it is given, by exact URL, under private URL schemes: the
vendored Overpass fonts (OFL, static/vendor/overpass-5.3.0), served as `pdffont:<file>` by
`resources()`, and whatever a caller adds to that map (a logo as `<scheme>:<sha256>`, say). Every
other URL is refused, and a refused URL fails the render: network URLs, `file:` and `data:` alike.
No request leaves the server and no file outside this map is read. Each render keeps its own image
cache, so an image is never reused from another document.

A render fails with `RenderError` instead of printing something other than the document asked
for: when a font file is missing or empty or a served font was not loaded (no silent fallback
face), when a served image cannot be decoded, when the renderer reports anything about a font, a
glyph or a resource at whatever level it reports it (a face it cannot load, a character no font
can draw, a relative URL with no base, an unreadable stylesheet), and when the PDF is empty or
larger than `MAX_PDF_BYTES`. A character no font can draw is `UnprintableText`, which carries the
characters' code points (never in its message) so that the caller can say which of its fields
holds one. Messages name the resource, never the document's text.

What reaches the log. The renderer's own messages (the `weasyprint` and `fontTools` loggers) can
quote the document's text: a missing glyph's message repeats the character. They never reach the
application's log. From the first render on, those loggers keep their records to themselves
(no propagation) and hand each to the render under way on its thread, which classifies it by its
template (a font, a glyph, a resource, or another message) without formatting it; a record from a
thread with no render under way is dropped. A render that heard any logs one line of codes and
counts (`pdf.renderer_messages glyph=2`), never text.

WeasyPrint needs Pango and HarfBuzz from the operating system (README: Local development; the
Dockerfile installs them). It is imported on first use, so the application starts where those
libraries are missing and a render there fails with a `RenderError` that says so.
"""

import logging
import threading
import weakref
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

FONT_URL_PREFIX = "pdffont:"
FONT_DIR = Path(settings.BASE_DIR) / "static" / "vendor" / "overpass-5.3.0"
FONTS = ("overpass-latin-wght-normal.woff2", "overpass-latin-ext-wght-normal.woff2")
# The subsets' ranges as static/css/app.css gives them (the middle dot, U+00B7, is left to the
# fallback face there and here).
_LATIN = (
    "U+0000-00B6, U+00B8-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, "
    "U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD"
)
_LATIN_EXT = (
    "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, U+0329, "
    "U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C0, U+2113, U+2C60-2C7F, "
    "U+A720-A7FF"
)
# Added to every render below the document's own styles (user origin): the Overpass faces, and
# Overpass as the default family with DejaVu Sans (fonts-dejavu-core) for what it lacks.
_FACES = [
    f'@font-face {{ font-family: "Overpass"; src: url("{FONT_URL_PREFIX}{name}") '
    f'format("woff2"); unicode-range: {ranges}; }}\n'
    for name, ranges in zip(FONTS, (_LATIN, _LATIN_EXT), strict=True)
]
BASE_STYLESHEET = "".join(_FACES) + 'html { font-family: "Overpass", "DejaVu Sans", sans-serif; }\n'
MAX_PDF_BYTES = 10 * 1024 * 1024
# Schemes a URL in an `allowed` map may not use: a served resource never looks like a fetch.
PUBLIC_SCHEMES = {"http", "https", "ftp", "file", "data"}

# The fonts each FontConfiguration has loaded: one shared by several layouts loads a face once.
_loaded_fonts = weakref.WeakKeyDictionary()


class RenderError(Exception):
    """The document could not be rendered as asked; nothing should be stored or sent."""


class UnprintableText(RenderError):
    """The document holds characters no font the renderer has can draw: it would print a box in
    their place. `codepoints` (a frozenset of ints) says which, for the caller to find the field
    that holds them; the message never does."""

    def __init__(self, codepoints):
        self.codepoints = frozenset(codepoints)
        count = len(self.codepoints)
        super().__init__(
            f"The PDF could not be rendered: {count} character{'s' * (count != 1)} of the "
            "document cannot be drawn by any font the renderer has."
        )


def _weasyprint():
    """The WeasyPrint names this module uses, imported on first use (its loggers held first: it
    parses its own stylesheets as it is imported)."""
    _hold_library_loggers()
    try:
        from weasyprint import CSS, HTML
        from weasyprint.text.fonts import FontConfiguration
        from weasyprint.urls import FatalURLFetchingError, URLFetcher, URLFetcherResponse
    except (ImportError, OSError) as exc:
        raise RenderError(
            "PDF rendering is not available on this server: WeasyPrint or the system libraries "
            "it needs (Pango, HarfBuzz) are not installed."
        ) from exc
    return CSS, HTML, FontConfiguration, FatalURLFetchingError, URLFetcher, URLFetcherResponse


def resources():
    """{url: (bytes, content type)}: the fonts every document may load. A missing or empty font
    file fails here, before anything is rendered."""
    try:
        served = {
            f"{FONT_URL_PREFIX}{name}": ((FONT_DIR / name).read_bytes(), "font/woff2")
            for name in FONTS
        }
    except OSError as exc:
        raise RenderError(f"The PDF fonts are not installed ({FONT_DIR}).") from exc
    _check_fonts(served)
    return served


def _check_fonts(allowed):
    """Refuse a font resource with no bytes: a face that cannot load is no face."""
    for url, (data, kind) in sorted(allowed.items()):
        if kind.startswith("font/") and not data:
            raise RenderError(f"A PDF font has no data: {url}")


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


# --- The renderer's messages (the module docstring: what reaches the log) ---------------------

# The libraries' loggers and the least level each hands on. WeasyPrint reports a font it cannot
# load at DEBUG before its WARNING, so it is heard from DEBUG; its progress steps are not messages;
# fontTools logs every table it reads and writes at DEBUG and INFO, its problems from WARNING.
LIBRARY_LEVELS = {
    "weasyprint": logging.DEBUG,
    "weasyprint.progress": logging.WARNING,
    "fontTools": logging.WARNING,
}
# Which of the renderer's messages fail a render, by code (_code_of).
FAILING = ("font", "glyph", "resource")
_GLYPH_WORDS = ("notdef", "glyph")
_FONT_WORDS = ("font", "subset", "emoji", "harfbuzz")
_RESOURCE_WORDS = ("url", "image", "stylesheet", "resource", "fetch", "load")


class _Heard:
    """What the renderer said during one render: a count per code, and the code points of the
    characters it drew as a box."""

    def __init__(self):
        self.counts = Counter()
        self.codepoints = set()

    def take(self, record):
        code = _code_of(record)
        if code is None:
            return
        self.counts[code] += 1
        if code == "glyph":
            found = _codepoint(record)
            if found is not None:
                self.codepoints.add(found)

    def failing(self):
        return [code for code in FAILING if self.counts[code]]


def _code_of(record):
    """A record's code from its template and level, never from its formatted text: "glyph" (a
    character drawn as a box), "font", "resource", "other" (any other warning: the stylesheet's
    syntax, say), or None for the libraries' own progress."""
    template = record.msg.lower() if isinstance(record.msg, str) else ""
    if record.name.split(".", 1)[0] == "fontTools":
        return "font"  # only its warnings and errors are heard (LIBRARY_LEVELS)
    if any(word in template for word in _GLYPH_WORDS):
        return "glyph"
    if any(word in template for word in _FONT_WORDS):
        return "font"
    if record.levelno >= logging.ERROR or any(word in template for word in _RESOURCE_WORDS):
        return "resource"  # WeasyPrint's errors are unreachable or unusable resources
    return "other" if record.levelno >= logging.WARNING else None


def _codepoint(record):
    """The code point a missing-glyph record names (WeasyPrint passes the character, then its
    code point), or None."""
    args = record.args if isinstance(record.args, tuple) else ()
    for arg in reversed(args):
        if type(arg) is int and 0 <= arg <= 0x10FFFF:
            return arg
        if isinstance(arg, str) and len(arg) == 1:
            return ord(arg)
    return None


class _Capture(logging.Handler):
    """The libraries' handler: each record to the render under way on its own thread, unformatted;
    dropped on a thread with no render under way."""

    def __init__(self):
        super().__init__(logging.NOTSET)
        self.local = threading.local()

    def renders(self):
        stack = getattr(self.local, "renders", None)
        if stack is None:
            stack = self.local.renders = []
        return stack

    def emit(self, record):
        stack = getattr(self.local, "renders", None)
        if stack:
            stack[-1].take(record)

    def handleError(self, record):  # noqa: N802 - logging's name
        pass  # a failure here must not print the record (logging's default does)


_CAPTURE = _Capture()


def _hold_library_loggers():
    """Keep the libraries' records from the application's log (the module docstring). Asserted at
    every render, so a logging configuration loaded later cannot undo it."""
    for name, level in LIBRARY_LEVELS.items():
        library = logging.getLogger(name)
        library.setLevel(level)
        library.disabled = False
        if name == "weasyprint.progress":
            continue  # its few warnings go on to "weasyprint"
        library.propagate = False
        if _CAPTURE not in library.handlers:
            library.addHandler(_CAPTURE)


_hold_library_loggers()


def _report(heard):
    """One log line of codes and counts for what the renderer said, never its text."""
    if heard.counts:
        summary = " ".join(f"{code}={heard.counts[code]}" for code in sorted(heard.counts))
        level = logging.WARNING if heard.failing() else logging.INFO
        logger.log(level, "pdf.renderer_messages %s", summary)


@contextmanager
def _failing_on_errors():
    """Turn anything WeasyPrint raises, and any message of it about a font, a glyph or a resource,
    into a RenderError that names neither the document's text nor the library's message."""
    *_, FatalURLFetchingError, _, _ = _weasyprint()
    heard = _Heard()
    stack = _CAPTURE.renders()
    stack.append(heard)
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
        stack.remove(heard)
        _report(heard)
    failing = heard.failing()
    if failing == ["glyph"] and heard.codepoints:
        raise UnprintableText(heard.codepoints)
    if failing:
        counts = ", ".join(f"{heard.counts[code]} about a {code}" for code in failing)
        raise RenderError(f"The PDF could not be rendered: the renderer reported {counts}.")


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
    """The PDF bytes of a laid-out `document`, within `MAX_PDF_BYTES`."""
    with _failing_on_errors():
        pdf = document.write_pdf()
    if not pdf or not pdf.startswith(b"%PDF-"):
        raise RenderError("The renderer did not produce a PDF.")
    if len(pdf) > MAX_PDF_BYTES:
        raise RenderError(f"The PDF is larger than {MAX_PDF_BYTES // (1024 * 1024)} MiB.")
    return pdf


def render_document(html, *, allowed=None, font_config=None):
    """The PDF bytes of `html`, loading only `allowed` (see `layout`)."""
    return write_pdf(layout(html, allowed=allowed, font_config=font_config))
