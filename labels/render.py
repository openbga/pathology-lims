"""Print one stock-sized page per container, cassette or slide.

Only the canonical identifier goes into a symbol. The QR side includes its four-module border.
Code 128 SVG is drawn at native size, including the generator's margins. Keep the text in normal
flow, then check the painted boxes as well as the page count. A long name or stain may wrap but
is never shortened to make it fit.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from unicodedata import normalize
from xml.etree import ElementTree

from barcode import Code128
from barcode.writer import SVGWriter
from django.core.exceptions import ValidationError
from django.views.decorators.debug import sensitive_variables
from qrcode import QRCode
from qrcode.constants import ERROR_CORRECT_M
from qrcode.image.svg import SvgPathFillImage

from core import pdf

from .models import Barcode, LabelKind

MAX_PAGES = 200
MM_PER_PX = Decimal("25.4") / 96
MODULE_MM = Decimal("0.25")
MARGIN_MM = Decimal("0.75")
GAP_MM = Decimal("0.5")
QR_BORDER = 4
FONTS_PT = (10, 8, 7, 6)
# Line height 1.3 at 6 pt, in mm.
MIN_LINE_MM = Decimal("1.3") * min(FONTS_PT) * Decimal("25.4") / 72
# The two unbreakable spans of a short identifier, measured in the bundled bold face at
# 6 pt. Round up to the next stock increment. Stock validation needs no native PDF libraries.
CASE_MM = Decimal("12.61")  # S26-000001 alone
REFERENCE = {
    LabelKind.CONTAINER: ("S26-000001-A", Decimal("14.98")),
    LabelKind.CASSETTE: ("S26-000001-A1", Decimal("15.80")),
    LabelKind.SLIDE: ("S26-000001-A-1", Decimal("16.67")),
}
TOO_SMALL = "The full label does not fit this stock. Ask a supervisor to choose larger stock."
NARROW = "Code 128 needs wider stock for this identifier. Choose wider stock or a QR code."


@dataclass(frozen=True)
class Symbol:
    svg: bytes
    width: Decimal
    height: Decimal


def _symbol(identifier, barcode):
    if len(identifier) > 60 or not re.fullmatch(
        r"[A-Z]{1,3}[0-9]{2}-[0-9]{6,}-[A-Z]{1,2}([1-9][0-9]*)?(-[1-9][0-9]*)?", identifier
    ):
        raise ValidationError("The identifier cannot be printed as a barcode.")
    if barcode == Barcode.QR:
        code = QRCode(error_correction=ERROR_CORRECT_M, border=QR_BORDER)
        code.add_data(identifier, optimize=0)
        code.make(fit=True)
        side = (code.modules_count + 2 * QR_BORDER) * MODULE_MM
        return Symbol(code.make_image(image_factory=SvgPathFillImage).to_string(), side, side)
    if barcode != Barcode.CODE128:
        raise ValidationError("Choose a barcode.")
    svg = Code128(identifier, writer=SVGWriter()).render(
        {
            "module_width": MODULE_MM,
            "module_height": 9,
            "quiet_zone": 3,
            "font_size": 0,
            "write_text": False,
            "with_doctype": False,
        }
    )
    # Read the whole image's dimensions, not just the black bars.
    root = ElementTree.fromstring(svg)
    return Symbol(
        svg,
        Decimal(root.attrib["width"].removesuffix("mm")),
        Decimal(root.attrib["height"].removesuffix("mm")),
    )


def _placements(layout, symbols, *, reference=False):
    """Try beside first, keeping a stacked option if the actual text needs more width."""
    width = layout.width_mm - 2 * MARGIN_MM
    height = layout.height_mm - 2 * MARGIN_MM

    def text_fits(w, h):
        lines = 1 + (layout.kind == LabelKind.SLIDE) + layout.include_name
        if reference:
            if w < CASE_MM:
                return False
            lines += w < REFERENCE[layout.kind][1]
        return h >= MIN_LINE_MM * lines

    minimum = max(symbol.width for symbol in symbols)
    placements = []
    if layout.barcode == Barcode.CODE128:
        if minimum > width:
            raise ValidationError(NARROW)
        if text_fits(width, height - max(symbol.height for symbol in symbols)):
            placements.append((None, False))
    elif minimum <= min(width, height):
        side = min(height, max(minimum, width / 3))
        if width >= 2 * minimum + GAP_MM and text_fits(width - side - GAP_MM, height):
            placements.append((side, True))
        if text_fits(width, height - minimum - GAP_MM):
            placements.append((minimum, False))
    if not placements:
        raise ValidationError(TOO_SMALL)
    return placements


def check_stock(layout):
    """Require room for a short identifier. Check actual text and symbols at issue."""
    identifier, _ = REFERENCE[layout.kind]
    _placements(layout, [_symbol(identifier, layout.barcode)], reference=True)


def check_count(items):
    # Bound the work done while the case and actor are held, including repeated containers.
    if (
        not items
        or any(type(item.pages) is not int or item.pages <= 0 for item in items)
        or sum(item.pages for item in items) > MAX_PAGES
    ):
        raise ValidationError(f"Choose between 1 and {MAX_PAGES} labels for one PDF.")


def _style(layout, font, side, beside):
    style = f"""
        @page {{ size: {layout.width_mm:f}mm {layout.height_mm:f}mm; margin: {MARGIN_MM}mm }}
        body {{ margin: 0; font-size: {font}pt; line-height: 1.3 }}
        section {{ display: table; width: 100%; table-layout: fixed; break-after: page }}
        article {{ display: {"table-row" if beside else "table-cell"}; vertical-align: middle;
                   height: {layout.height_mm - 2 * MARGIN_MM:f}mm }}
        img {{ display: block; margin: 0 auto }}
        main {{ text-align: center; white-space: pre-wrap; overflow-wrap: break-word }}
        strong {{ display: block; overflow-wrap: normal }}
        span {{ display: inline-block; white-space: nowrap }}
    """
    if side is not None:
        style += f"img {{ width: {side:f}mm; height: {side:f}mm }}"
    if beside:
        style += f"""
            aside, main {{ display: table-cell; vertical-align: middle;
                          height: {layout.height_mm - 2 * MARGIN_MM:f}mm }}
            aside {{ width: {side:f}mm; padding-right: {GAP_MM}mm }}
            main {{ text-align: left }}
        """
    elif side is not None:
        style += f"aside {{ padding-bottom: {GAP_MM}mm }}"
    return f"<style>{style}</style>"


def _same_size(pixels, millimeters):
    return abs(Decimal(str(pixels)) * MM_PER_PX - millimeters) < Decimal("0.001")


@sensitive_variables()
def _fits(document, expected, side):
    """Use the renderer's own page coordinates (CSS pixels), tolerating rounding only."""
    if len(document.pages) != len(expected):
        return False
    epsilon = 0.01
    for page, (symbol, content) in zip(document.pages, expected, strict=True):
        width, height = side or symbol.width, side or symbol.height
        area = page._page_box
        left, top = area.content_box_x(), area.content_box_y()
        images = 0
        text = []
        for box in area.descendants():
            if hasattr(box, "replacement"):
                images += 1
                if not _same_size(box.width, width) or not _same_size(box.height, height):
                    return False
            elif hasattr(box, "text"):
                text.append(box.text)
            else:
                continue
            x, y = box.content_box_x(), box.content_box_y()
            if (
                x < left - epsilon
                or x + box.width > left + area.width + epsilon
                or y < top - epsilon
                or y + box.height > top + area.height + epsilon
            ):
                return False
        # Wrapping can move spaces between text boxes. Every printed character must remain.
        if images != 1 or "".join("".join(text).split()) != content:
            return False
    return True


@sensitive_variables()
def render_pdf(layout, items, *, patient_name="", demonstration=False):
    check_count(items)
    if layout.include_name != bool(patient_name):
        raise ValidationError("The name setting does not match the label.")
    symbols = [_symbol(item.identifier, layout.barcode) for item in items]
    placements = _placements(layout, symbols)
    allowed = pdf.resources()
    fields, sections, expected = [], [], []
    for index, (item, symbol) in enumerate(zip(items, symbols, strict=True)):
        url = f"labelcode:{index}"
        allowed[url] = (symbol.svg, "image/svg+xml")
        text = [
            ("the identifier", item.identifier),
            ("the stain", normalize("NFC", item.stain)),
            ("the patient's name", normalize("NFC", patient_name)),
            ("the demonstration mark", "DEMO" if demonstration else ""),
        ]
        fields.extend(text)
        lines = "".join(f"<div>{escape(value)}</div>" for _, value in text[1:] if value)
        prefix, sequence, suffix = item.identifier.split("-", 2)
        identifier = f"<span>{prefix}-{sequence}</span><span>-{suffix}</span>"
        contents = (
            f'<aside><img src="{url}" alt=""></aside>'
            f"<main><strong>{identifier}</strong>{lines}</main>"
        )
        sections.extend([f"<section><article>{contents}</article></section>"] * item.pages)
        content = "".join(char for _, value in text for char in value if not char.isspace())
        expected.extend([(symbol, content)] * item.pages)
    pdf.check_printable(fields, allowed=allowed)
    body = "".join(sections)
    for side, beside in placements:
        for font in FONTS_PT:
            document = pdf.layout(_style(layout, font, side, beside) + body, allowed=allowed)
            if _fits(document, expected, side):
                return pdf.write_pdf(document)
    raise ValidationError(TOO_SMALL)
