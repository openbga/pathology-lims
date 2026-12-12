"""The proof that every character a report accepts prints as itself (core.pdf.ACCEPTED).

`document()` is one HTML document holding each accepted character on a line of its own, in each
weight a report prints a value in (WEIGHTS: reports/report.html prints values at 400, the signer at
600, the laboratory and the parts' headings at 700); a space stands between two letters. `render()`
prints it through core.pdf, as a report is printed. `misprinted(text)` reads the text Poppler's
`pdftotext -raw` takes back out of that PDF and returns every line that did not come back as
itself. A space prints as a blank, and that is its proof: the two letters come back as themselves,
in order, on the line, with a space or nothing between them.

The proof is complete by construction. No accepted character is a combining mark, so each is
drawn by one glyph of its own and carries its own text in the file; the proof's file holds every
accepted character at once, in each weight, and each reads back as itself there, so no two of them
share a glyph or its text (but the spaces, which may be drawn from one blank and read back as
one). A value made of accepted characters therefore reads back as itself, whatever it puts side by
side. A letter typed with a separate accent is printed composed
(reports.render.composed): a second proof (`decomposed_lines`) types every accepted letter that
has a canonical decomposition as its parts, and each must come back as the composed letter.

It runs on Linux twice: in the unit tests (reports/tests/test_printable_characters.py) and in the
built image (`manage.py print_proof`, run by the container-smoke job of
.github/workflows/checks.yml, which reads the PDF back with Poppler on the runner: Poppler is not
in the image). A character that does not come back as itself is taken off core.pdf.ACCEPTED.
"""

import re
import unicodedata
from html import escape

from core.pdf import ACCEPTED, render_document

WEIGHTS = (400, 600, 700)
# A line: its code point and weight, joined so that no kerning parts them, then its text.
_LINE = re.compile(r"([0-9A-F]{4,6})/([0-9]{3}) ?\[(.*)\]")


def sample(point):
    """The text that proves `point`: the character itself, or a space between two letters."""
    character = chr(point)
    return f"a{character}b" if unicodedata.category(character) == "Zs" else character


def _as_itself(point, expected):
    """What `point`'s line may come back as: its text, composed (NFC); for a space, its two letters
    with a space, nothing or the space itself between them."""
    if unicodedata.category(chr(point)) == "Zs":
        return {unicodedata.normalize("NFC", f"a{gap}b") for gap in ("", " ", chr(point))}
    return {unicodedata.normalize("NFC", expected)}


def lines(points=None):
    """(code point, weight, text) of every line of the proof, in its order."""
    points = sorted(ACCEPTED if points is None else points)
    return [(point, weight, sample(point)) for point in points for weight in WEIGHTS]


def decomposed_lines():
    """(code point, weight, text) of a second proof: every accepted letter that has a canonical
    decomposition, typed as its parts (NFD), in each weight. A report prints it composed
    (reports.render.composed), and it must come back as the composed letter."""
    letters = [
        point
        for point in sorted(ACCEPTED)
        if unicodedata.category(chr(point)).startswith("L")
        and unicodedata.normalize("NFD", chr(point)) != chr(point)
    ]
    return [
        (point, weight, unicodedata.normalize("NFD", chr(point)))
        for point in letters
        for weight in WEIGHTS
    ]


def document(of=None, spell=None):
    """The proof's HTML: a paragraph per line of `of` (by default `lines()`), its code point and
    weight, then its text, spelled by `spell` when given, in brackets."""
    paragraphs = "".join(
        f'<p style="font-weight: {weight}">{point:04X}/{weight} '
        f"[{escape(spell(text) if spell else text)}]</p>"
        for point, weight, text in (lines() if of is None else of)
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Printing proof</title>'
        "<style>@page { size: A4; margin: 10mm; } html { font-size: 7pt; line-height: 1.3; } "
        "p { margin: 0; }</style></head><body>" + paragraphs + "</body></html>"
    )


def render(of=None, spell=None):
    """The proof's PDF, printed as a report is (core.pdf)."""
    return render_document(document(of, spell))


def misprinted(text, of=None):
    """Every (code point, weight, what came back or None) of the proof's lines (`of`, by default
    `lines()`) that `text`, the output of `pdftotext -raw` for the rendered proof, does not hold
    once and as itself, in the proof's order."""
    read = {}
    for line in text.splitlines():
        found = _LINE.fullmatch(line.strip(" \f\r"))
        if found:
            read.setdefault((int(found[1], 16), int(found[2])), []).append(found[3])
    failed = []
    for point, weight, expected in lines() if of is None else of:
        came = read.get((point, weight), [])
        if len(came) != 1 or unicodedata.normalize("NFC", came[0]) not in _as_itself(
            point, expected
        ):
            failed.append((point, weight, came[0] if came else None))
    return failed
