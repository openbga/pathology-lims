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
for: when a font file is missing or a served font was not loaded (no silent fallback face), when
a served image cannot be decoded, when WeasyPrint reports any other unusable resource (a relative
URL with no base, an unreadable stylesheet), and when the PDF is empty or larger than
`MAX_PDF_BYTES`. Messages name the resource, never the document's text.

WeasyPrint needs Pango and HarfBuzz from the operating system (README: Local development; the
Dockerfile installs them). It is imported on first use, so the application starts where those
libraries are missing and a render there fails with a `RenderError` that says so.
"""

import logging
import threading
import weakref
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings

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


def _weasyprint():
    """The WeasyPrint names this module uses, imported on first use."""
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
    """{url: (bytes, content type)}: the fonts every document may load. A missing font file fails
    here, before anything is rendered."""
    try:
        return {
            f"{FONT_URL_PREFIX}{name}": ((FONT_DIR / name).read_bytes(), "font/woff2")
            for name in FONTS
        }
    except OSError as exc:
        raise RenderError(f"The PDF fonts are not installed ({FONT_DIR}).") from exc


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


class _Errors(logging.Handler):
    """WeasyPrint's error records for this thread: each is an unreachable or unusable resource."""

    def __init__(self):
        super().__init__(logging.ERROR)
        self.thread = threading.get_ident()
        self.messages = []

    def emit(self, record):
        if record.thread == self.thread:
            self.messages.append(record.getMessage())


@contextmanager
def _failing_on_errors():
    """Turn anything WeasyPrint raises or reports as an error into a RenderError."""
    *_, FatalURLFetchingError, _, _ = _weasyprint()
    logger = logging.getLogger("weasyprint")
    errors = _Errors()
    logger.addHandler(errors)
    try:
        yield
    except RenderError:
        raise
    except FatalURLFetchingError as exc:
        raise RenderError(f"{exc}: {exc.__cause__}"[:300]) from exc
    except Exception as exc:
        raise RenderError(f"The PDF could not be rendered: {exc.__class__.__name__}") from exc
    finally:
        logger.removeHandler(errors)
    if errors.messages:
        raise RenderError(f"The PDF could not be rendered: {errors.messages[0]}"[:300])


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
