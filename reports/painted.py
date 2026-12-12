"""What a PDF's pages paint, read from the file itself: a small reader for the printing proof
(reports.proof.misdrawn), written for the PDFs core.pdf writes and strict about everything else.

`painted_lines(pdf)` walks the page tree from the document catalog: each page's own content
streams, and the form XObjects they paint, with the fonts their resources name (resources inherited
from the page tree included). Content no page paints is never read. Text is cut into lines where a
text object begins or the text position is set again; glyphs drawn invisibly (text rendering mode 3
or 7) are not painted, so not read. Each glyph shown is kept with the font that shows it: its
declared family (the name after the subset tag) and its embedded font program, read with fontTools,
so a glyph's outline is the one the page paints. A font of a kind this reader does not read (not a
Type 0 font over a TrueType CID font with the Identity-H encoding), whose program is missing or
cannot be read, or a content stream it cannot decode (any filter but Flate) paints nothing it will
vouch for: such a font's glyphs are kept with no program, and a page or form whose content it
cannot read leaves the whole file unread (no line), so a check built on it fails.
"""

import io
import re
import zlib
from functools import cached_property

from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

_SPACE = b"\x00\t\n\x0c\r "
_DELIMITER = b"()<>[]{}/%"
_NUMBER = re.compile(rb"[-+]?(\d+\.?\d*|\.\d+)")


class Unreadable(Exception):
    """The file holds something this reader does not read."""


class Name(str):
    """A PDF name, without its slash."""


class Ref(int):
    """A reference to an indirect object, by its number."""


class Stream:
    def __init__(self, dictionary, raw):
        self.dictionary, self.raw = dictionary, raw

    def data(self, document):
        """The decoded bytes: no filter, or Flate without a predictor; anything else is refused."""
        filters = document.resolve(self.dictionary.get("Filter"))
        filters = [] if filters is None else filters if isinstance(filters, list) else [filters]
        parameters = document.resolve(self.dictionary.get("DecodeParms"))
        data = self.raw
        for name in filters:
            if name != "FlateDecode" or (parameters and parameters != [None]):
                raise Unreadable(f"stream filter {name}")
            try:
                data = zlib.decompress(data)
            except zlib.error as error:
                raise Unreadable("stream") from error
        return data


class _Parser:
    def __init__(self, data, position=0):
        self.data, self.position = data, position

    def skip(self):
        data, position = self.data, self.position
        while position < len(data):
            if data[position] in _SPACE:
                position += 1
            elif data[position] == ord("%"):
                while position < len(data) and data[position] not in b"\r\n":
                    position += 1
            else:
                break
        self.position = position

    def token(self):
        self.skip()
        start = self.position
        while self.position < len(self.data) and self.data[self.position] not in (
            _SPACE + _DELIMITER
        ):
            self.position += 1
        return self.data[start : self.position]

    def value(self):
        self.skip()
        data, position = self.data, self.position
        if position >= len(data):
            raise Unreadable("end of data")
        if data.startswith(b"<<", position):
            self.position += 2
            found = {}
            while True:
                self.skip()
                if data.startswith(b">>", self.position):
                    self.position += 2
                    return found
                key = self.value()
                if not isinstance(key, Name):
                    raise Unreadable("dictionary key")
                found[key] = self.value()
        character = data[position : position + 1]
        if character == b"[":
            self.position += 1
            found = []
            while True:
                self.skip()
                if data.startswith(b"]", self.position):
                    self.position += 1
                    return found
                found.append(self.value())
        if character == b"<":
            end = data.index(b">", position)
            self.position = end + 1
            digits = re.sub(rb"\s", b"", data[position + 1 : end])
            return bytes.fromhex((digits + b"0" * (len(digits) % 2)).decode())
        if character == b"(":
            return self._literal()
        if character == b"/":
            self.position += 1
            name = self.token()
            name = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), name)
            return Name(name.decode("latin-1"))
        word = self.token()
        if not word:
            raise Unreadable("token")
        if _NUMBER.fullmatch(word):
            if b"." in word:
                return float(word)
            mark = self.position
            generation = self.token()
            if generation.isdigit() and self.token() == b"R":
                return Ref(int(word))
            self.position = mark
            return int(word)
        return {b"true": True, b"false": False, b"null": None}.get(word, word)

    def _literal(self):
        data, position, depth, found = self.data, self.position + 1, 1, bytearray()
        while position < len(data):
            byte = data[position]
            if byte == ord("\\"):
                position += 2
                continue
            if byte == ord("("):
                depth += 1
            elif byte == ord(")"):
                depth -= 1
                if not depth:
                    self.position = position + 1
                    return bytes(found)
            found.append(byte)
            position += 1
        raise Unreadable("string")


class Document:
    """The objects of a PDF file, by number, those in object streams included."""

    def __init__(self, pdf):
        self.objects = {}
        skip_to = 0
        for found in re.finditer(rb"(\d+)\s+(\d+)\s+obj\b", pdf):
            if found.start() < skip_to:
                continue
            parser = _Parser(pdf, found.end())
            try:
                value = parser.value()
            except Unreadable, ValueError:
                continue
            parser.skip()
            if isinstance(value, dict) and pdf.startswith(b"stream", parser.position):
                start = parser.position + len(b"stream")
                start += 2 if pdf.startswith(b"\r\n", start) else 1
                length = value.get("Length")
                if isinstance(length, int) and not isinstance(length, Ref):
                    end, raw = start + length, pdf[start : start + length]
                else:
                    end = pdf.find(b"endstream", start)
                    raw = pdf[start:end].rstrip(b"\r\n")
                if end < start:
                    continue
                value = Stream(value, raw)
                skip_to = end
            self.objects[int(found[1])] = value
        for value in list(self.objects.values()):
            if isinstance(value, Stream) and value.dictionary.get("Type") == "ObjStm":
                self._unpack(value)

    def _unpack(self, stream):
        try:
            data = stream.data(self)
            count, first = int(stream.dictionary["N"]), int(stream.dictionary["First"])
            header = _Parser(data[:first])
            pairs = [(header.value(), header.value()) for _ in range(count)]
            for number, offset in pairs:
                if number not in self.objects:
                    self.objects[number] = _Parser(data, first + offset).value()
        except Unreadable, KeyError, ValueError, TypeError:
            return

    def resolve(self, value):
        seen = 0
        while isinstance(value, Ref):
            value = self.objects.get(value)
            seen += 1
            if seen > 32:
                raise Unreadable("reference loop")
        return value

    @cached_property
    def catalog(self):
        for value in self.objects.values():
            if isinstance(value, dict) and value.get("Type") == "Catalog":
                return value
        raise Unreadable("no catalog")

    def pages(self):
        """Each page's dictionary, in order, with its inherited resources."""
        found = []

        def walk(node, resources, depth):
            node = self.resolve(node)
            if not isinstance(node, dict) or depth > 32:
                raise Unreadable("page tree")
            resources = node.get("Resources", resources)
            if node.get("Type") == "Pages":
                for kid in self.resolve(node.get("Kids")) or ():
                    walk(kid, resources, depth + 1)
            else:
                found.append((node, self.resolve(resources) or {}))

        walk(self.catalog.get("Pages"), None, 0)
        return found


class Font:
    """A font a page uses: its declared family and its embedded program (or None)."""

    def __init__(self, document, dictionary):
        self.family, self.program, self.cid_to_gid = None, None, None
        self._outlines = {}
        dictionary = document.resolve(dictionary)
        if not isinstance(dictionary, dict):
            return
        name = str(document.resolve(dictionary.get("BaseFont")) or "")
        self.family = name.partition("+")[2] if "+" in name else name
        try:
            self.program, self.cid_to_gid = _program(document, dictionary)
        except Exception:  # fontTools' and the file's errors vary with the damage
            self.program, self.cid_to_gid = None, None

    def outline(self, cid):
        """The outline the font paints for character id `cid` (None where it paints nothing it
        holds): its glyph's drawing, components decomposed."""
        if cid not in self._outlines:
            self._outlines[cid] = None
            if self.program is not None:
                gid = cid
                if self.cid_to_gid is not None:
                    gid = int.from_bytes(self.cid_to_gid[2 * cid : 2 * cid + 2], "big")
                order = self.program.getGlyphOrder()
                if gid < len(order):
                    try:
                        self._outlines[cid] = outline(self.program, order[gid])
                    except Exception:  # a glyph the program cannot draw paints nothing read
                        self._outlines[cid] = None
        return self._outlines[cid]


def _program(document, dictionary):
    if dictionary.get("Subtype") != "Type0" or dictionary.get("Encoding") != "Identity-H":
        raise Unreadable("font kind")
    (descendant,) = document.resolve(dictionary.get("DescendantFonts"))
    descendant = document.resolve(descendant)
    if descendant.get("Subtype") != "CIDFontType2":
        raise Unreadable("font kind")
    descriptor = document.resolve(descendant.get("FontDescriptor"))
    stream = document.resolve(descriptor.get("FontFile2"))
    if not isinstance(stream, Stream):
        raise Unreadable("font program")
    program = TTFont(io.BytesIO(stream.data(document)), lazy=False)
    if "glyf" not in program:
        raise Unreadable("font program")
    mapping = document.resolve(descendant.get("CIDToGIDMap", Name("Identity")))
    if isinstance(mapping, Stream):
        return program, mapping.data(document)
    if mapping != "Identity":
        raise Unreadable("CID to glyph map")
    return program, None


def outline(font, name):
    """A glyph's outline, components decomposed: a tuple of (pen operation, points)."""
    glyphs = font.getGlyphSet()
    pen = DecomposingRecordingPen(glyphs)
    glyphs[name].draw(pen)
    return tuple(
        (operation, tuple(None if point is None else tuple(point) for point in points))
        for operation, points in pen.value
    )


# A content-stream operation this reader acts on.
_OPERATION = re.compile(
    rb"/(?P<font>[^\s/\[\]<>()]+)\s+[-+\d.]+\s+Tf\b"
    rb"|(?P<mode>\d)\s+Tr\b"
    rb"|(?P<line>\bBT\b|\bTm\b|\bTd\b|\bTD\b|\bT\*)"
    rb"|\[(?P<shown>[^\]]*)\]\s*TJ\b"
    rb"|<(?P<one>[0-9A-Fa-f\s]*)>\s*Tj\b"
    rb"|/(?P<xobject>[^\s/\[\]<>()]+)\s+Do\b"
)


def painted_lines(pdf):
    """The lines of glyphs the PDF's pages paint, in order: each a list of (Font, character id).
    A file this reader cannot read paints no line, and nor does a file with any page, or any form a
    page paints, whose content it cannot read: what that page paints is unknown, so the reader
    vouches for none of the file, whichever other pages hold the lines."""
    lines, fonts = [], {}
    try:
        document = Document(pdf)
        for page, resources in document.pages():
            contents = document.resolve(page.get("Contents"))
            streams = contents if isinstance(contents, list) else [contents] if contents else []
            try:
                data = b"\n".join(document.resolve(stream).data(document) for stream in streams)
            except AttributeError as exc:
                raise Unreadable("A page's content is not a stream.") from exc
            _paint(document, data, resources, lines, fonts, 0)
    except Unreadable:
        return []
    return [line for line in lines if line]


def _paint(document, data, resources, lines, fonts, depth):
    if depth > 8:
        raise Unreadable("Forms nested deeper than this reader follows.")
    font_names = document.resolve(resources.get("Font")) or {}
    xobjects = document.resolve(resources.get("XObject")) or {}
    font, visible = None, True
    lines.append([])
    for operation in _OPERATION.finditer(data):
        if operation["font"]:
            reference = font_names.get(operation["font"].decode("latin-1"))
            key = (id(resources), operation["font"])
            if key not in fonts:
                fonts[key] = Font(document, reference)
            font = fonts[key]
        elif operation["mode"]:
            visible = operation["mode"] not in (b"3", b"7")
        elif operation["line"]:
            lines.append([])
        elif operation["xobject"]:
            form = document.resolve(xobjects.get(operation["xobject"].decode("latin-1")))
            if isinstance(form, Stream) and form.dictionary.get("Subtype") == "Form":
                inner = document.resolve(form.dictionary.get("Resources")) or resources
                _paint(document, form.data(document), inner, lines, fonts, depth + 1)
                lines.append([])
        elif visible:
            shown = (
                operation["shown"]
                if operation["shown"] is not None
                else b"<" + operation["one"] + b">"
            )
            for digits in re.findall(rb"<([0-9A-Fa-f\s]*)>", shown):
                digits = re.sub(rb"\s", b"", digits)
                for start in range(0, len(digits) - 3, 4):
                    lines[-1].append((font, int(digits[start : start + 4], 16)))
