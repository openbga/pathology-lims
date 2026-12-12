"""What a report prints is what has been proven to print (core.pdf.ACCEPTED, reports.proof): every
accepted character, printed in each weight a report prints a value in, comes back as itself from
the finished file, read with Poppler; any other character refuses the sign-out, naming its field.
Synthetic text only."""

import io
import re
import subprocess
import unicodedata
from pathlib import Path

import pydyf
import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from fontTools.ttLib import TTFont

from core import pdf
from reports import proof
from reports.render import composed
from reports.tests.conftest import poppler_program

REPORT = Path(settings.BASE_DIR, "reports/templates/reports/report.html")


def read_text(data):
    return subprocess.run(
        [poppler_program("pdftotext"), "-raw", "-", "-"],
        input=data,
        capture_output=True,
        check=True,
    ).stdout.decode()


def named(failed):
    return [f"{proof.label(key)} at {weight}: {came!r}" for key, weight, came in failed]


def test_every_accepted_character_and_named_sequence_prints_as_itself_in_every_weight(renderer):
    data = proof.render()
    # On the page: one glyph per character, each the character's own, as the file shows them.
    assert not proof.misdrawn(data), named(proof.misdrawn(data))
    # In the text read back.
    assert not proof.misprinted(read_text(data)), named(proof.misprinted(read_text(data)))
    # Printed from each served family (the Latin Extended letters from their own), and no other.
    listing = subprocess.run(
        [poppler_program("pdffonts"), "-"], input=data, capture_output=True, check=True
    ).stdout.decode()
    faces = {line.split()[0].split("+", 1)[-1] for line in listing.splitlines()[2:]}
    extended = {face for face in faces if face.startswith("Report-Overpass-Ext")}
    latin = {face for face in faces if face.startswith("Report-Overpass")} - extended
    wide = {face for face in faces if face.startswith("Report-DejaVu-Sans")}
    assert latin and extended and wide and faces == latin | extended | wide, faces


def test_the_glyph_proof_sees_a_substitution_whose_text_reads_back_as_typed(renderer, monkeypatch):
    # 6a28ac0's stylesheet: the faces' substitution features left on. Overpass draws "->" as an
    # arrow, and the text still reads back "->": only the glyphs shown tell.
    switched = re.search(r"html, html \* \{ font-feature-settings:[^}]*\}\n", pdf.BASE_STYLESHEET)
    monkeypatch.setattr(pdf, "BASE_STYLESHEET", pdf.BASE_STYLESHEET.replace(switched[0], ""))
    arrows = [line for line in proof.sequence_lines() if "->" in line[2] or "|v" in line[2]]
    data = proof.render(arrows)
    misdrawn = {(key, weight) for key, weight, _ in proof.misdrawn(data, arrows)}
    misprinted = {(key, weight) for key, weight, _ in proof.misprinted(read_text(data), arrows)}
    right = next(key for key, _, text in arrows if text == "->")
    assert {(right, weight) for weight in proof.WEIGHTS} <= misdrawn - misprinted
    assert misdrawn == {(key, weight) for key, weight, _ in arrows}


def test_every_accepted_letter_typed_as_its_parts_comes_back_composed_in_every_weight(renderer):
    # As a report prints a value: composed (NFC) where it is rendered (reports.render.composed).
    of = proof.decomposed_lines()
    assert {point for point, _, _ in of} == {
        point
        for point in pdf.ACCEPTED
        if unicodedata.category(chr(point)).startswith("L")
        and unicodedata.decomposition(chr(point))
        and not unicodedata.decomposition(chr(point)).startswith("<")
    }
    data = proof.render(of, spell=composed)
    assert not proof.misdrawn(data, of, spell=composed)
    failed = proof.misprinted(read_text(data), of)
    assert not failed, named(failed)


def test_the_proof_holds_every_accepted_character_in_each_weight_a_report_prints_a_value_in():
    # The report's own weights: its text (400), the signer (600), the laboratory's name and the
    # parts' headings (700, also the headings' default).
    weights = {int(weight) for weight in re.findall(r"font-weight:\s*(\d+)", REPORT.read_text())}
    assert weights | {400, 700} == set(proof.WEIGHTS)
    assert {(point, weight) for point, weight, _ in proof.character_lines()} == {
        (point, weight) for point in pdf.ACCEPTED for weight in proof.WEIGHTS
    }
    assert {weight for _, weight, _ in proof.sequence_lines()} == set(proof.WEIGHTS)


def gsub_features(face):
    return {
        record.FeatureTag for record in TTFont(face.path())["GSUB"].table.FeatureList.FeatureRecord
    }


def test_every_substitution_feature_of_every_served_face_is_switched_off():
    carried = set().union(*(gsub_features(face) for face in pdf.FACES))
    assert carried and set(pdf.SUBSTITUTIONS) == carried
    rule = re.search(
        r"html, html \* \{ font-feature-settings: ([^}]*) !important; \}", pdf.BASE_STYLESHEET
    )
    assert rule and {f'"{tag}" 0' for tag in carried} == set(rule[1].split(", "))
    # Positioning stays: no GPOS feature is named.
    for face in pdf.FACES:
        positioning = {
            r.FeatureTag for r in TTFont(face.path())["GPOS"].table.FeatureList.FeatureRecord
        }
        assert not positioning & set(pdf.SUBSTITUTIONS)


def test_a_required_feature_no_setting_switches_off_reaches_no_accepted_character():
    # HarfBuzz applies a script's required feature whatever the settings (DejaVu's " RQD", for
    # N'Ko). Every glyph its lookups and the lookups they call can match is none of an accepted
    # character's.
    for face in pdf.FACES:
        font = TTFont(face.path())
        table = font["GSUB"].table
        own = {name for point, name in font.getBestCmap().items() if point in pdf.ACCEPTED}
        required = set()
        for script in table.ScriptList.ScriptRecord:
            systems = [script.Script.DefaultLangSys] + [
                r.LangSys for r in script.Script.LangSysRecord
            ]
            for system in filter(None, systems):
                if system.ReqFeatureIndex != 0xFFFF:
                    feature = table.FeatureList.FeatureRecord[system.ReqFeatureIndex].Feature
                    required |= set(feature.LookupListIndex)
        reached, pending = set(), list(required)
        while pending:
            index = pending.pop()
            if index in reached:
                continue
            reached.add(index)
            lookup = table.LookupList.Lookup[index]
            for sub in lookup.SubTable:
                sub = getattr(sub, "ExtSubTable", sub)
                glyphs = set(getattr(sub, "mapping", {}) or {}) | set(
                    getattr(sub, "ligatures", {}) or {}
                )
                for coverage in [
                    getattr(sub, "Coverage", None),
                    *getattr(sub, "InputCoverage", []),
                ]:
                    glyphs |= set(coverage.glyphs) if coverage else set()
                for name in ("InputClassDef", "BacktrackClassDef", "LookAheadClassDef"):
                    definition = getattr(sub, name, None)
                    glyphs |= set(definition.classDefs) if definition else set()
                assert not glyphs & own, (face.file, index, sorted(glyphs & own)[:5])
                for rules in getattr(sub, "ChainSubClassSet", None) or []:
                    for rule in rules.ChainSubClassRule if rules else []:
                        pending += [record.LookupListIndex for record in rule.SubstLookupRecord]
        assert not required or reached


def test_the_sequences_are_those_the_substitution_rules_name():
    found = dict(proof.sequences())
    # Overpass's contextual arrows, with the arrows they were drawn as.
    assert {text: found[text] for text in ("->", "<-", "<->", "^|", "|v", "^|v")} == dict(
        zip(("->", "<-", "<->", "^|", "|v", "^|v"), "→←↔↑↓↕", strict=True)
    )
    # The ligatures of both faces, the fractions, the localized forms.
    for text in (
        "ff",
        "fi",
        "fl",
        "ffi",
        "ffl",
        "st",
        "\u017ft",
        "!?",
        "1/2",
        "l\u00b7l",
        "\u00edj",
    ):
        assert text in found, text
    assert all(len(text) > 1 and all(ord(c) in pdf.ACCEPTED for c in text) for text in found)
    assert len(proof.sequence_lines()) == 3 * sum(1 + 2 * bool(former) for former in found.values())


def test_a_letter_is_one_character_no_combining_mark_is_accepted():
    # So every accepted character is drawn by one glyph with its own text (reports.proof).
    marks = {p for p in pdf.ACCEPTED if unicodedata.category(chr(p)) in ("Mn", "Mc", "Me")}
    assert not marks, [f"U+{point:04X}" for point in sorted(marks)]
    assert proof.sample(0x0126) == "\u0126"


def test_a_space_is_proven_as_a_blank_between_two_letters():
    assert proof.sample(0x00A0) == "a\u00a0b"
    blank = "00A0/400 [a\u00a0b]"
    for came in ("a b", "ab", "a\u00a0b"):
        assert proof.misprinted(proof_as_read(**{blank: f"00A0/400 [{came}]"})) == []
    for came in ("a-b", "b a", "a  b", "a"):
        assert proof.misprinted(proof_as_read(**{blank: f"00A0/400 [{came}]"})) == [
            (0x00A0, 400, came)
        ]
    # The letters on two lines: the line holds neither.
    parted = proof_as_read(**{blank: "00A0/400 [a\nb]"})
    assert proof.misprinted(parted) == [(0x00A0, 400, None)]


# Every space (Zs) a served face holds, but the Ogham space mark, which DejaVu Sans draws as a
# stroke, and the en and em quads, which compose to the en and em spaces; no face holds the
# ideographic space (U+3000).
SPACES = {0x0020, 0x00A0, *range(0x2002, 0x200B), 0x202F, 0x205F}


def test_the_spaces_on_the_list_are_the_blanks_a_served_face_holds():
    every = {point for point in range(0x3001) if unicodedata.category(chr(point)) == "Zs"}
    assert every & pdf.ACCEPTED == SPACES
    # The en and em quads compose (NFC) to the en and em spaces, and print as those.
    assert every - SPACES == {0x1680, 0x3000, 0x2000, 0x2001}
    held = set()
    for face in pdf.FACES:
        font = TTFont(face.path())
        cmap = font.getBestCmap()
        for point in every & set(cmap):
            held.add(point)
            if point in SPACES:  # a blank glyph: no outline
                assert font["glyf"][cmap[point]].numberOfContours == 0, f"U+{point:04X}"
    assert held == SPACES | {0x1680, 0x2000, 0x2001}


def proof_as_read(**changed):
    """The proof's text as pdftotext would give it back, with `changed` lines ({line: text})."""
    lines = [f"{proof.label(key)}/{weight} [{text}]" for key, weight, text in proof.lines()]
    return "\n".join(changed.get(line, line) for line in lines)


AMACRON = f"0100/400 [{chr(0x0100)}]"


def test_the_check_names_each_line_that_did_not_come_back_as_itself():
    assert proof.misprinted(proof_as_read()) == []
    # A space lost to kerning before the text, and a page break, change nothing.
    assert proof.misprinted(proof_as_read(**{"0041/400 [A]": "\f0041/400[A]"})) == []
    bad = proof_as_read(**{AMACRON: "0100/400 [A \u0100 ]", f"0126/700 [{chr(0x126)}]": ""})
    assert proof.misprinted(bad) == [(0x0100, 400, "A \u0100 "), (0x0126, 700, None)]
    assert proof.misprinted(proof_as_read() + "\n0041/600 [A]") == [(0x0041, 600, "A")]


def test_the_command_checks_the_text_read_back(tmp_path):
    path = tmp_path / "proof.txt"
    path.write_text(proof_as_read(), encoding="utf-8")
    out = io.StringIO()
    call_command("print_proof", str(path), check=True, stdout=out)
    assert "came back as itself" in out.getvalue()
    path.write_text(proof_as_read(**{AMACRON: "0100/400 [A \u0100 ]"}), encoding="utf-8")
    err = io.StringIO()
    with pytest.raises(CommandError, match="1 of"):
        call_command("print_proof", str(path), check=True, stderr=err)
    assert "U+0100 at weight 400" in err.getvalue()


def test_the_command_writes_the_proof_and_checks_its_glyphs(renderer, tmp_path, monkeypatch):
    path = tmp_path / "proof.pdf"
    call_command("print_proof", str(path), stdout=io.StringIO())
    assert path.read_bytes().startswith(b"%PDF-")
    out = io.StringIO()
    call_command("print_proof", str(path), glyphs=True, stdout=out)
    assert "drawn with its own glyphs" in out.getvalue()
    # Printed with the faces' substitutions on (6a28ac0's stylesheet): the glyph check fails.
    switched = re.search(r"html, html \* \{ font-feature-settings:[^}]*\}\n", pdf.BASE_STYLESHEET)
    monkeypatch.setattr(pdf, "BASE_STYLESHEET", pdf.BASE_STYLESHEET.replace(switched[0], ""))
    call_command("print_proof", str(path), stdout=io.StringIO())
    err = io.StringIO()
    with pytest.raises(CommandError, match="not drawn with their own glyphs"):
        call_command("print_proof", str(path), glyphs=True, stderr=err)
    assert "sequence Q" in err.getvalue()


def test_no_two_served_files_share_a_family_weight_and_style():
    # Every face is upright; a family of several files differs by weight.
    assert len({(face.family, face.weight) for face in pdf.FACES}) == len(pdf.FACES)
    assert pdf.FAMILIES == tuple(dict.fromkeys(face.family for face in pdf.FACES))
    stack = ", ".join(f'"{family}"' for family in pdf.FAMILIES)
    assert f"html {{ font-family: {stack}; }}\n" in pdf.BASE_STYLESHEET
    assert "font-style" not in pdf.BASE_STYLESHEET


def test_every_accepted_character_is_held_by_the_face_that_draws_it():
    assert pdf.printable() == pdf.ACCEPTED


@pytest.mark.parametrize(
    "text",
    [
        "\u0531\u0562",  # Armenian
        "\u05d0\u05d1",  # Hebrew
        "\u0639\u064a\u0646",  # Arabic
        "\u2603",  # a symbol of another block
        "Example\u200bname",  # a zero-width space
        "Example\u1680name",  # the Ogham space mark, drawn as a stroke
        "Example\u3000name",  # the ideographic space, which no face holds
        "Example\u202ename",  # a right-to-left override
        "Exam\u00adple",  # a soft hyphen
        "D\u00b4Example",  # a spacing accent
        "\u01c4",  # a digraph letter
        "Example\x0bname",  # a control character other than a line break or a tab
    ],
)
def test_a_character_off_the_list_is_refused_even_where_a_face_holds_it(text):
    with pytest.raises(pdf.UnprintableText) as refused:
        pdf.check_printable([("the patient's name", text)])
    assert refused.value.fields == ("the patient's name",)
    assert text not in str(refused.value)


def test_the_list_decides_not_the_faces():
    """DejaVu Sans holds these, and they are refused."""
    regular = set(TTFont(pdf.WIDE_FONT_DIR / pdf.WIDE_FONTS[0], lazy=True).getBestCmap())
    for point in (0x0531, 0x05D0, 0x2603, 0x200B, 0x00AD, 0x1680, 0x00B4):
        assert point in regular and point not in pdf.ACCEPTED, f"U+{point:04X}"


def test_the_scripts_the_help_names_are_accepted():
    for text in (
        "\u017dlu\u0165ou\u010dk\u00fd, fa\u00e7ade, \u00d8re, \u0152uvre, \u0141\u00f3d\u017a",
        "\u0126\u0259lena, \u0112riks B\u0113rzi\u0146\u0161, Nguy\u1ec5n",
        "\u1f08\u03bd\u03b5\u03bb\u03af\u03bd\u03b1, \u0391\u03b8\u03ae\u03bd\u03b1",
        "\u0410\u0432\u0435\u043d\u0430, \u0490\u0430\u043d\u043d\u0430, \u040e",
        "7 \u00b1 2 \u00b5m \u00b7 3 \u00b0C \u2013 5 \u2264 6 \u00d7 10\u2079",
        "\u201cquoted\u201d \u2018single\u2019 \u2116 1 \u00bd \u20ac \u2026",
        "line one\nline two\ttabbed\r\n",
        # Spaces a word processor puts in: no-break, narrow no-break, thin, figure, en, em.
        "7\u00a0mm, 5\u202f%, 3\u2009cm, 10\u2007000, a\u2002b\u2003c",
    ):
        pdf.check_printable([("the field", text)])


@pytest.mark.parametrize(
    "text",
    [
        "\u0301",  # a combining accent on its own
        "Example \u0301name",  # after a space
        "7\u0301",  # after a digit
        "\u042e\u0301\u043b\u0438\u044f",  # a letter and an accent with no single character
        "\u0259\u0304lena",
        "An\u1ecd\u0328la",  # two accents, composing to a letter and one accent left over
        "q\u0301\u0323",
    ],
)
def test_an_accent_left_over_once_composed_is_refused(text):
    with pytest.raises(pdf.UnprintableText) as refused:
        pdf.check_printable([("the patient's name", composed(text))])
    assert refused.value.fields == ("the patient's name",)


@pytest.mark.parametrize(
    ("text", "printed"),
    [
        ("e\u0301", "\u00e9"),
        ("e\u0323\u0302", "\u1ec7"),  # in either order
        ("e\u0302\u0323", "\u1ec7"),
        ("\u03b1\u0313\u0301\u0345", "\u1f84"),
        ("\u0418\u0306", "\u0419"),
    ],
)
def test_a_letter_typed_with_its_accents_apart_prints_when_they_form_one_character(text, printed):
    assert composed(text) == printed
    pdf.check_printable([("the patient's name", composed(text))])


# --- The glyph check reads what the pages paint, from the programs that paint it -----------------


SPECIMEN = [
    (point, weight, proof.sample(point)) for point in map(ord, "AbĦЖ5") for weight in proof.WEIGHTS
]


def specimen(finisher=None):
    return pdf.layout(proof.document(SPECIMEN)).write_pdf(finisher=finisher)


def test_the_two_instancers_agree_and_weights_and_letters_lie_far_apart(renderer, monkeypatch):
    # The renderer's instance of a variable face and the one made here agree exactly.
    monkeypatch.setattr(proof, "VARIABLE_TOLERANCE", 0)
    assert proof.misdrawn(specimen(), SPECIMEN) == []
    monkeypatch.undo()
    margin = 4 * proof.VARIABLE_TOLERANCE
    for family in (pdf.LATIN_FAMILY, pdf.LATIN_EXT_FAMILY):
        (face,) = [face for face in pdf.FACES if face.family == family]
        held = set(TTFont(face.path()).getBestCmap()) & pdf.ACCEPTED
        for point in held:
            if unicodedata.category(chr(point)) == "Zs":
                continue
            outlines = [proof._expected(family, weight, chr(point))[0] for weight in proof.WEIGHTS]
            for first, second in zip(outlines, outlines[1:], strict=False):
                # Measured: at least 8 font units apart (600 and 700), against a tolerance of 1.
                assert not proof.same_outline(first, second, margin), (family, chr(point))
    # DejaVu Sans is two static faces: Book at 400, Bold at 600 and 700, read exactly. Its glyphs
    # differ between them, but for two drawn alike in both files.
    alike = {
        chr(point)
        for point in pdf.ACCEPTED
        if (book := proof._expected(pdf.WIDE_FAMILY, 400, chr(point))[0])
        and book == proof._expected(pdf.WIDE_FAMILY, 700, chr(point))[0]
    }
    assert alike == {"℮", "ℹ"}
    # Two letters differ in their very operations, at any tolerance.
    hbar = proof._expected(pdf.LATIN_EXT_FAMILY, 400, "Ħ")[0]
    letter_b = proof._expected(pdf.LATIN_FAMILY, 400, "b")[0]
    assert not proof.same_outline(hbar, letter_b, 1000)


def objects_with(output, key):
    return [o for o in output.objects if isinstance(o, pydyf.Dictionary) and key in o]


def no_program(document, output):
    for descriptor in objects_with(output, "FontFile2"):
        del descriptor["FontFile2"]


def junk_program(document, output):
    for descriptor in objects_with(output, "FontFile2"):
        program = output.objects[int(descriptor["FontFile2"].split()[0])]
        program.stream = [b"not a font program"]


def another_kind(document, output):
    for descriptor in objects_with(output, "FontFile2"):
        descriptor["FontFile3"] = descriptor.pop("FontFile2")
    for font in objects_with(output, "Subtype"):
        if font["Subtype"] == "/CIDFontType2":
            font["Subtype"] = "/CIDFontType0"


def invisible(document, output):
    page = output.objects[int(output.page_references[0].split()[0])]
    content = output.objects[int(page["Contents"].split()[0])]
    content.stream = [line.replace(b"BT", b"BT 3 Tr") for line in content.stream]


@pytest.mark.parametrize(
    "finisher",
    [no_program, junk_program, another_kind, invisible],
    ids=["no-program", "unreadable-program", "font-of-another-kind", "drawn-invisibly"],
)
def test_a_glyph_not_painted_by_a_readable_program_fails(renderer, finisher):
    assert len(proof.misdrawn(specimen(finisher), SPECIMEN)) == len(SPECIMEN)


def as_form(document, output):
    page = output.objects[int(output.page_references[0].split()[0])]
    content = output.objects[int(page["Contents"].split()[0])]
    form = pydyf.Stream(
        content.stream,
        {
            "Type": "/XObject",
            "Subtype": "/Form",
            "BBox": pydyf.Array([0, 0, 1000, 1000]),
            "Resources": page["Resources"],
        },
        compress=content.compress,
    )
    output.add_object(form)
    caller = pydyf.Stream([b"/Fx1 Do"])
    output.add_object(caller)
    page["Resources"] = pydyf.Dictionary({"XObject": pydyf.Dictionary({"Fx1": form.reference})})
    page["Contents"] = caller.reference


def test_a_line_a_page_paints_through_a_form_is_read(renderer):
    assert proof.misdrawn(specimen(as_form), SPECIMEN) == []
