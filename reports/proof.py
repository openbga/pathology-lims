"""The proof that every character a report accepts prints as itself (core.pdf.ACCEPTED).

`document()` is one HTML document holding each accepted character on a line of its own, in each
weight a report prints a value in (WEIGHTS: reports/report.html prints values at 400, the signer at
600, the laboratory and the parts' headings at 700); a space stands between two letters. It also
holds every sequence of accepted characters that a substitution rule of a served face names
(`sequences`: read from the faces' GSUB tables with fontTools), alone and beside the character the
face would have drawn it as, in both orders. `render()` prints it through core.pdf, as a report is
printed. It is read back twice:

- `misdrawn(pdf)` reads the glyphs the finished file shows, line by line, and returns every line not
  drawn one glyph per character, each the character's own glyph in the face that drew it (the
  faces' character maps; the renderer keeps the faces' glyph ids when it subsets them). This sees a
  substitution whose text still reads back as typed, as "->" drawn as an arrow did.
- `misprinted(text)` reads the text Poppler's `pdftotext -raw` takes back out of the file and
  returns every line that did not come back as itself. A space prints as a blank, and that is its
  proof: the two letters come back as themselves, in order, on the line, with a space or nothing
  between them.

What it proves is true by construction. No substitution feature of a served face is on (core.pdf
SUBSTITUTIONS), so a character can only be drawn by its own glyph, whatever stands beside it; no
accepted character is a combining mark, so each glyph carries its own character's text; and the
proof's file holds every accepted character at once, in each weight, each drawn by its own glyph
and read back as itself there, so no two share a glyph or its text (but the spaces, which may be
drawn from one blank and read back as one). A value made of accepted characters therefore prints
and reads back as itself. A letter typed with a separate accent is printed composed
(reports.render.composed): a second proof (`decomposed_lines`) types every accepted letter that has
a canonical decomposition as its parts, and each must come back as the composed letter.

It runs on Linux twice: in the unit tests (reports/tests/test_printable_characters.py) and in the
built image (`manage.py print_proof`, run by the container-smoke job of
.github/workflows/checks.yml, which reads the PDF back with Poppler on the runner, Poppler not
being in the image, and checks its glyphs with Python in the image). A character that does not
come back as itself is taken off core.pdf.ACCEPTED.
"""

import re
import unicodedata
import zlib
from functools import cache
from html import escape

from fontTools.agl import toUnicode
from fontTools.ttLib import TTFont

from core.pdf import ACCEPTED, FACES, render_document

WEIGHTS = (400, 600, 700)
# A line: its label (a code point, or Q and a sequence's number, a and b for it beside the character
# it was drawn as) and weight, joined so that no kerning parts them, then its text.
_LABEL = r"([0-9A-F]{4,6}|Q[0-9]{3}[ab]?)/([0-9]{3})"
_LINE = re.compile(_LABEL + r" ?\[(.*)\]")
_DRAWN_LABEL = re.compile(_LABEL + r" \[")


def sample(point):
    """The text that proves `point`: the character itself, or a space between two letters."""
    character = chr(point)
    return f"a{character}b" if unicodedata.category(character) == "Zs" else character


def label(key):
    return f"{key:04X}" if isinstance(key, int) else key


def _as_itself(key, expected):
    """What a line may come back as: its text, composed (NFC); for a space, its two letters with a
    space, nothing or the space itself between them."""
    if isinstance(key, int) and unicodedata.category(chr(key)) == "Zs":
        return {unicodedata.normalize("NFC", f"a{gap}b") for gap in ("", " ", chr(key))}
    return {unicodedata.normalize("NFC", expected)}


def character_lines(points=None):
    """(code point, weight, text) of every accepted character (or of `points`), in each weight."""
    points = sorted(ACCEPTED if points is None else points)
    return [(point, weight, sample(point)) for point in points for weight in WEIGHTS]


def sequence_lines():
    """(label, weight, text) of every sequence a substitution rule names (`sequences`), in each
    weight: alone (Qnnn), then followed (Qnnna) and preceded (Qnnnb) by the character the face would
    have drawn it as, where it names one."""
    found = []
    for number, (text, former) in enumerate(sequences(), 1):
        found.append((f"Q{number:03d}", text))
        if former:
            found += [(f"Q{number:03d}a", text + former), (f"Q{number:03d}b", former + text)]
    return [(key, weight, text) for key, text in found for weight in WEIGHTS]


def lines():
    """(label, weight, text) of every line of the proof, in its order."""
    return character_lines() + sequence_lines()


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


# --- The sequences the faces' substitution rules name --------------------------------------------


@cache
def _font(path):
    return TTFont(path, lazy=False)


def _accepted_by_glyph(font):
    """{glyph name: the accepted characters the face's character map draws with it}."""
    found = {}
    for point, name in font.getBestCmap().items():
        if point in ACCEPTED:
            found.setdefault(name, []).append(chr(point))
    return {name: sorted(characters) for name, characters in found.items()}


def _rule_positions(lookup_type, table, glyphs):
    """Each rule of a GSUB subtable as (its positions, context included, as lists of glyph names;
    the glyph a ligature draws, or None)."""
    if lookup_type == 4:
        for first, ligatures in table.ligatures.items():
            for ligature in ligatures:
                yield [[first], *([part] for part in ligature.Component)], ligature.LigGlyph
    elif lookup_type == 6 and table.Format == 3:
        positions = [coverage.glyphs for coverage in reversed(table.BacktrackCoverage)]
        positions += [coverage.glyphs for coverage in table.InputCoverage]
        positions += [coverage.glyphs for coverage in table.LookAheadCoverage]
        yield positions, None
    elif lookup_type == 6 and table.Format == 1:
        for first, rules in zip(table.Coverage.glyphs, table.ChainSubRuleSet, strict=True):
            for rule in rules.ChainSubRule if rules else ():
                parts = [*reversed(rule.Backtrack), first, *rule.Input, *rule.LookAhead]
                yield [[name] for name in parts], None
    elif lookup_type == 6 and table.Format == 2:

        def members(definition, number):
            if number:
                return [name for name, k in definition.classDefs.items() if k == number]
            # Class 0: every glyph in no other class.
            return [name for name in glyphs if name not in definition.classDefs]

        for number, rules in enumerate(table.ChainSubClassSet or ()):
            first = [
                name
                for name in table.Coverage.glyphs
                if table.InputClassDef.classDefs.get(name, 0) == number
            ]
            for rule in rules.ChainSubClassRule if rules else ():
                positions = [members(table.BacktrackClassDef, k) for k in reversed(rule.Backtrack)]
                positions += [first] + [members(table.InputClassDef, k) for k in rule.Input]
                positions += [members(table.LookAheadClassDef, k) for k in rule.LookAhead]
                yield positions, None
    elif lookup_type == 5:
        raise NotImplementedError("A served face has a contextual substitution (GSUB type 5).")


@cache
def sequences():
    """Every sequence of two or more accepted characters that a substitution rule of a served face
    names (its input with its context), in the faces' order, once: (text, the accepted character
    the face would have drawn it as, or None). A rule whose positions each admit several characters
    gives as many sequences as its largest position admits, each character of each position in one
    of them, rather than every combination (a fraction rule admits any ten digits in a row). A
    one-character input is the proof's own line for that character."""
    found = {}
    for face in FACES:
        font = _font(face.path())
        accepted = _accepted_by_glyph(font)
        glyphs = font.getGlyphOrder()
        for lookup in font["GSUB"].table.LookupList.Lookup:
            for table in lookup.SubTable:
                kind = lookup.LookupType
                if kind == 7:
                    kind, table = table.ExtensionLookupType, table.ExtSubTable
                for positions, drawn_as in _rule_positions(kind, table, glyphs):
                    options = [
                        sorted({c for name in position for c in accepted.get(name, ())})
                        for position in positions
                    ]
                    if len(options) < 2 or not all(options):
                        continue
                    former = _character_of(drawn_as, accepted)
                    for k in range(max(map(len, options))):
                        text = "".join(choice[k % len(choice)] for choice in options)
                        if text not in found or (former and not found[text]):
                            found[text] = former
    return tuple(found.items())


def _character_of(name, accepted):
    """The accepted character a glyph draws, by the face's character map or the glyph's name."""
    if name is None:
        return None
    if name in accepted:
        return accepted[name][0]
    text = toUnicode(name)
    return text if len(text) == 1 and ord(text) in ACCEPTED else None


# --- The document --------------------------------------------------------------------------------


def document(of=None, spell=None):
    """The proof's HTML: a paragraph per line of `of` (by default `lines()`), its label and weight,
    then its text, spelled by `spell` when given, in brackets."""
    paragraphs = "".join(
        f'<p style="font-weight: {weight}">{label(key)}/{weight} '
        f"[{escape(spell(text) if spell else text)}]</p>"
        for key, weight, text in (lines() if of is None else of)
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Printing proof</title>'
        "<style>@page { size: A4; margin: 10mm; } html { font-size: 7pt; line-height: 1.3; } "
        "p { margin: 0; }</style></head><body>" + paragraphs + "</body></html>"
    )


def render(of=None, spell=None):
    """The proof's PDF, printed as a report is (core.pdf)."""
    return render_document(document(of, spell))


# --- Reading it back -----------------------------------------------------------------------------


def _key(text):
    return text if text.startswith("Q") else int(text, 16)


def misprinted(text, of=None):
    """Every (label, weight, what came back or None) of the proof's lines (`of`, by default
    `lines()`) that `text`, the output of `pdftotext -raw` for the rendered proof, does not hold
    once and as itself, in the proof's order. A label is a code point (an int) or a sequence's."""
    read = {}
    for line in text.splitlines():
        found = _LINE.fullmatch(line.strip(" \f\r"))
        if found:
            read.setdefault((_key(found[1]), int(found[2])), []).append(found[3])
    failed = []
    for key, weight, expected in lines() if of is None else of:
        came = read.get((key, weight), [])
        if len(came) != 1 or unicodedata.normalize("NFC", came[0]) not in _as_itself(key, expected):
            failed.append((key, weight, came[0] if came else None))
    return failed


# A text operator of a content stream: a font, a new line (a text matrix or move), or glyphs shown.
_OPERATOR = re.compile(
    rb"/(?P<font>[A-Za-z0-9]+)\s+[-\d.]+\s+Tf\b"
    rb"|(?P<line>\bBT\b|\bTm\b|\bTd\b|\bTD\b|\bT\*)"
    rb"|\[(?P<shown>[^\]]*)\]\s*TJ\b"
    rb"|<(?P<one>[0-9A-Fa-f]*)>\s*Tj\b"
)


@cache
def _face_maps(path):
    """(glyph id by character, a character by glyph id) of a served face."""
    font = _font(path)
    by_character = {chr(point): font.getGlyphID(name) for point, name in font.getBestCmap().items()}
    by_glyph = {}
    for character, glyph in sorted(by_character.items(), key=lambda item: ord(item[0])):
        by_glyph.setdefault(glyph, character)
    return by_character, by_glyph


def _face_of(name):
    """The served face a PDF font's PostScript name (its family, hyphenated, then a style) is."""
    for face in sorted(FACES, key=lambda face: -len(face.family)):
        family = face.family.replace(" ", "-")
        if name == family or name.startswith(family + "-"):
            faces = [served for served in FACES if served.family == face.family]
            if len(faces) == 1:
                return faces[0]
            weight = 700 if "Bold" in name[len(family) :] else 400
            return next(served for served in faces if served.weight == weight)
    return None


def drawn_lines(pdf):
    """The lines of glyphs the PDF shows, in the order drawn: each a list of (served face or None,
    glyph id). The renderer (WeasyPrint) keeps each face's glyph ids in the subsets it embeds and
    names each font resource by its subset tag."""
    streams = []
    for found in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", pdf, re.S):
        try:
            streams.append(zlib.decompress(found[1]))
        except zlib.error:
            streams.append(found[1])
    names = {}
    for chunk in (pdf, *streams):
        for tag, name in re.findall(rb"/BaseFont\s*/([A-Z]{6})\+([A-Za-z0-9-]+)", chunk):
            names[tag.decode()] = _face_of(name.decode())
    drawn, line, face = [], None, None
    for stream in streams:
        for operator in _OPERATOR.finditer(stream):
            if operator["font"]:
                face = names.get(operator["font"].decode())
            elif operator["line"]:
                line = []
                drawn.append(line)
            else:
                shown = (
                    operator["shown"]
                    if operator["shown"] is not None
                    else b"<" + operator["one"] + b">"
                )
                for hexes in re.findall(rb"<([0-9A-Fa-f]*)>", shown):
                    for start in range(0, len(hexes), 4):
                        line.append((face, int(hexes[start : start + 4], 16)))
    return [line for line in drawn if line]


def _drawn_text(line):
    """A drawn line read as the characters whose glyphs it shows ("?" for any other glyph)."""
    return "".join(
        _face_maps(face.path())[1].get(glyph, "?") if face else "?" for face, glyph in line
    )


def misdrawn(pdf, of=None, spell=None):
    """Every (label, weight, the line as drawn or None) of the proof's lines (`of`, by default
    `lines()`, spelled by `spell` as `document` spells them) that the PDF does not draw once, one
    glyph per character, each the character's own glyph in the face that drew it; a space a face
    lacks may be drawn with the face's own space (HarfBuzz's fallback for spaces)."""
    drawn = {}
    for line in drawn_lines(pdf):
        found = _DRAWN_LABEL.match(_drawn_text(line))
        if found:
            drawn.setdefault((_key(found[1]), int(found[2])), []).append(line)
    failed = []
    for key, weight, text in lines() if of is None else of:
        expected = f"{label(key)}/{weight} [{spell(text) if spell else text}]"
        shown = drawn.get((key, weight), [])
        if len(shown) != 1 or not _own_glyphs(shown[0], expected):
            failed.append((key, weight, _drawn_text(shown[0]) if shown else None))
    return failed


def _own_glyphs(line, expected):
    if len(line) != len(expected):
        return False
    for (face, glyph), character in zip(line, expected, strict=True):
        if face is None:
            return False
        by_character = _face_maps(face.path())[0]
        own = by_character.get(character)
        if own is None and unicodedata.category(character) == "Zs":
            own = by_character.get(" ")
        if glyph != own:
            return False
    return True
