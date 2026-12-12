"""The proof that every character a report accepts prints as itself (core.pdf.ACCEPTED).

`document()` is one HTML document holding each accepted character on a line of its own, in each
weight a report prints a value in (WEIGHTS: reports/report.html prints values at 400, the signer at
600, the laboratory and the parts' headings at 700); a space stands between two letters. It also
holds every sequence of accepted characters that a substitution rule of a served face names
(`sequences`: read from the faces' GSUB tables with fontTools), alone and beside the character the
face would have drawn it as, in both orders. `render()` prints it through core.pdf, as a report is
printed. It is read back twice:

- `misdrawn(pdf)` reads what the file's pages paint (reports.painted: the page tree, each page's
  own content and the fonts its resources name), and for each glyph its outline in the font program
  the file embeds for the font that paints it. A line passes when one page paints it once, one
  glyph per character, each glyph's outline the served face's outline for that character at the
  weight the line states: a static face's exactly, a variable face's as instanced at that weight
  here, within VARIABLE_TOLERANCE. The painting font must declare that face's family, and each
  line's label is itself read from the outlines painted. A line no page paints fails, as does one
  painted by a font of a kind the reader does not read, or whose program is missing or unreadable.
  So it sees a substitution whose text still reads back as typed ("->" drawn as an arrow), a font
  program swapped for another face's, and a line printed at another weight than it states. A page
  or form whose content the reader cannot read fails every line, whichever pages hold them.
- `misprinted(text)` reads the text Poppler's `pdftotext -raw` takes back out of the file and
  returns every line that did not come back as itself. A space prints as a blank, and that is its
  proof: the two letters come back as themselves, in order, on the line, with a space or nothing
  between them.

What the two establish, and no more: in the proof's file, every accepted character, and every
sequence of them a substitution rule names (sampled: every admitted character at every position of
each rule), is painted by a page at each weight a report prints a value in, with the served face's
own outline for each character in turn, from the font program the file embeds, and its text reads
back as itself (a special space as a blank or nothing between its neighbours). They do not
establish that a stylesheet leaves a painted glyph visible (clipping, colour, placement, transforms,
something painted over it): that is a matter of a report's layout, tested on the report itself
(reports/tests/test_render.py, test_review_round1_printing.py: every long value stays on the paper,
and test_review_round2_printing.py: maximum-length values through pagination), and the proof's own
layout is shipped code.
They read the proof, not a report. A report is printed by the same renderer with the same faces and
stylesheet: no substitution feature on (core.pdf SUBSTITUTIONS), so a character is drawn by its own
glyph whatever stands beside it; no combining mark accepted, so each glyph carries its own
character's text; every value composed. A letter typed with a separate accent is printed composed
(reports.render.composed): a second proof (`decomposed_lines`) types every accepted letter that has
a canonical decomposition as its parts, and each must be painted and come back as the composed
letter.

It runs on Linux twice: in the unit tests (reports/tests/test_printable_characters.py) and in the
built image (`manage.py print_proof`, run by the container-smoke job of
.github/workflows/checks.yml, which reads the PDF back with Poppler on the runner, Poppler not
being in the image, and checks its glyphs with Python in the image). A character that does not
come back as itself is taken off core.pdf.ACCEPTED.
"""

import io
import re
import unicodedata
from functools import cache
from html import escape

from fontTools.agl import toUnicode
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

from core.pdf import ACCEPTED, FACES, LATIN_FAMILY, render_document

from . import painted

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


# --- What the pages paint ------------------------------------------------------------------------

# How far, in font units (Overpass has 1,000 to the em), an outline the renderer instanced from a
# variable face may lie from the same face instanced here (fontTools' instancer, written out as the
# renderer writes it), for the rounding of the two instancers. A static face's outline must be the
# served one exactly. Measured on the full proof: the two agree exactly; one character's outlines
# lie at least 15 units apart between 400 and 600 and at least 8 between 600 and 700, and two
# different characters' (Ħ and b) differ in their very operations (reports/tests).
VARIABLE_TOLERANCE = 1
# The characters a line's label is made of, read from the outlines painted.
_LABEL_CHARACTERS = "0123456789ABCDEFQab/ ["


def _family_of(name):
    """The served family a PDF font's declared name (the family, hyphenated, then a style) is."""
    for family in sorted({face.family for face in FACES}, key=len, reverse=True):
        hyphenated = family.replace(" ", "-")
        if name == hyphenated or name.startswith(hyphenated + "-"):
            return family
    return None


def _matched(family, weight):
    """The served face of `family` a document asking for `weight` gets (CSS font matching)."""
    faces = [face for face in FACES if face.family == family]
    if len(faces) == 1:
        return faces[0]
    exact = [face for face in faces if face.weight == weight]
    heavier = sorted((face for face in faces if face.weight > weight), key=lambda f: f.weight)
    lighter = sorted((face for face in faces if face.weight < weight), key=lambda f: -f.weight)
    order = exact + (heavier + lighter if weight > 500 else lighter + heavier)
    return order[0]


@cache
def _instance(path, weight):
    """A served face as printed at `weight`: a variable face instanced there (fontTools), a static
    face as it is."""
    font = TTFont(path)
    if "fvar" not in font:
        return font
    # Written out and read again, as the renderer writes its instance: coordinates rounded alike.
    written = io.BytesIO()
    instancer.instantiateVariableFont(font, {"wght": weight}, static=True).save(written)
    written.seek(0)
    return TTFont(written)


@cache
def _expected(family, weight, character):
    """(The outline `family` paints `character` with at `weight`, whether the face is variable);
    the outline is None where the face holds no glyph for it. A space the face lacks is painted
    with the face's own space (HarfBuzz's fallback for spaces)."""
    face = _matched(family, weight)
    font = _instance(face.path(), weight if face.weight is None else None)
    cmap = font.getBestCmap()
    name = cmap.get(ord(character))
    if name is None and unicodedata.category(character) == "Zs":
        name = cmap.get(0x20)
    return (painted.outline(font, name) if name else None), face.weight is None


def same_outline(drawn, served, tolerance):
    """Whether two outlines are one: the same operations on the same number of points, each point
    within `tolerance` font units on both axes."""
    if drawn == served:
        return True
    if drawn is None or served is None or len(drawn) != len(served):
        return False
    for (operation, points), (other, others) in zip(drawn, served, strict=True):
        if operation != other or len(points) != len(others):
            return False
        for point, other_point in zip(points, others, strict=True):
            if point is None or other_point is None:
                if point is not other_point:
                    return False
            elif max(abs(point[0] - other_point[0]), abs(point[1] - other_point[1])) > tolerance:
                return False
    return True


@cache
def _label_outlines():
    return tuple(
        (_expected(LATIN_FAMILY, weight, character)[0], character)
        for weight in WEIGHTS
        for character in _LABEL_CHARACTERS
    )


def _read_label(line):
    """A painted line's label, read from the outlines its first glyphs paint (no name or text the
    file declares is trusted), up to and with " [", or as far as it can be read."""
    text = ""
    for font, cid in line:
        drawn = font.outline(cid) if font else None
        character = next(
            (
                c
                for served, c in _label_outlines()
                if same_outline(drawn, served, VARIABLE_TOLERANCE)
            ),
            None,
        )
        if drawn is None or character is None:
            break
        text += character
        if text.endswith(" ["):
            break
    return text


def _painted_as(line, expected, weight):
    """Whether `line` paints `expected`, one glyph per character, each glyph's outline the served
    face's for the character at `weight`, in the family the painting font declares."""
    if len(line) != len(expected):
        return False
    for (font, cid), character in zip(line, expected, strict=True):
        family = _family_of(font.family) if font else None
        if family is None:
            return False
        served, variable = _expected(family, weight, character)
        tolerance = VARIABLE_TOLERANCE if variable else 0
        if served is None or not same_outline(font.outline(cid), served, tolerance):
            return False
    return True


def _as_read(line, expected, weight):
    """A painted line for a report of what failed: each glyph its expected character where it is
    that character's outline, else "?"."""
    read = []
    for index, (font, cid) in enumerate(line):
        character = expected[index] if index < len(expected) else ""
        family = _family_of(font.family) if font else None
        ok = family and character and _painted_as([(font, cid)], character, weight)
        read.append(character if ok else "?")
    return "".join(read)


def misdrawn(pdf, of=None, spell=None):
    """Every (label, weight, the line as painted or None) of the proof's lines (`of`, by default
    `lines()`, spelled by `spell` as `document` spells them) that the PDF's pages do not paint once,
    one glyph per character, each glyph's outline in the embedded font program the served face's
    outline for that character at the line's weight (reports.painted reads the pages, their fonts
    and programs). A line no page paints, a font of a kind not read or with no readable program, a
    font of no served family, fails."""
    painted_lines = {}
    for line in painted.painted_lines(pdf):
        found = _DRAWN_LABEL.match(_read_label(line))
        if found:
            painted_lines.setdefault((_key(found[1]), int(found[2])), []).append(line)
    failed = []
    for key, weight, text in lines() if of is None else of:
        expected = f"{label(key)}/{weight} [{spell(text) if spell else text}]"
        shown = painted_lines.get((key, weight), [])
        if len(shown) != 1 or not _painted_as(shown[0], expected, weight):
            failed.append((key, weight, _as_read(shown[0], expected, weight) if shown else None))
    return failed
