"""Read back actual PDFs, including the dark and light modules of the finished symbols."""

import io
import re
import socket
import subprocess
from decimal import Decimal

import pytest
from barcode import Code128
from django.core.exceptions import ValidationError
from PIL import Image
from qrcode import QRCode
from qrcode.constants import ERROR_CORRECT_M

from core import pdf
from labels.models import Barcode, LabelLayout
from labels.render import MAX_PAGES, check_stock, render_pdf
from labels.seed import DEMO_STOCK
from labels.selectors import LabelItem
from reports.tests.conftest import poppler_program

pytestmark = pytest.mark.usefixtures("renderer")

SHORT = "S26-000123-A1-2"
LONG = "XYZ26-2147483647-ZZ32767-32767"


def stock(width="57.25", height="32.50", *, kind="slide", code="qr", named=False):
    return LabelLayout(
        kind=kind,
        width_mm=Decimal(width),
        height_mm=Decimal(height),
        barcode=code,
        include_name=named,
    )


def item(identifier=SHORT, *, stain="HE", pages=1):
    return LabelItem(1, identifier, stain, pages, 0, "")


def read(data, program, *args):
    return subprocess.run(
        [poppler_program(program), *args],
        input=data,
        capture_output=True,
        check=True,
    ).stdout


def texts(data):
    return read(data, "pdftotext", "-layout", "-", "-").decode().split("\f")[:-1]


def raster(data):
    # 20 pixels per millimeter, five per minimum module.
    image = read(data, "pdftoppm", "-singlefile", "-r", "508", "-gray", "-")
    return Image.open(io.BytesIO(image))


@pytest.mark.parametrize(
    "kind,identifier,stain",
    [
        ("container", "S26-000123-A", ""),
        ("cassette", "S26-000123-A1", ""),
        ("slide", SHORT, "HE"),
        ("slide", "S26-000123-A-1", "Unstained"),
    ],
)
def test_demo_sizes_fit_and_the_readable_identifier_is_complete(kind, identifier, stain):
    data = render_pdf(
        stock(*DEMO_STOCK[kind], kind=kind), [item(identifier, stain=stain)], demonstration=True
    )
    [text] = texts(data)
    assert "".join(text.split()) == f"{identifier}{stain}DEMO"


@pytest.mark.parametrize("code", list(Barcode))
def test_exact_stock_per_item_and_intact_nfc_text(code, monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("The label renderer tried to make an outside connection.")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    layout = stock("100.25", "32.47", code=code, named=True)
    name = "Zze\u0301xample, <Qq> & Co"
    data = render_pdf(
        layout,
        [item(LONG), item("XYZ26-2147483647-ZZ-2", stain="Unstained")],
        patient_name=name,
        demonstration=True,
    )
    first, second = texts(data)
    assert LONG in "".join(first.split()) and "HE" in first
    assert "XYZ26-2147483647-ZZ-2" in "".join(second.split()) and "Unstained" in second
    for page in (first, second):
        assert "Zzéxample, <Qq> & Co" in " ".join(page.split()) and "DEMO" in page
    info = read(data, "pdfinfo", "-f", "1", "-l", "2", "-").decode()
    sizes = re.findall(r"Page\s+\d+ size:\s+([\d.]+) x ([\d.]+) pts", info)
    assert len(sizes) == 2
    for width, height in sizes:
        for points, mm in [(width, layout.width_mm), (height, layout.height_mm)]:
            assert abs(Decimal(points) * Decimal("25.4") / 72 - mm) < Decimal("0.001")


def assert_qr(page, identifier, left, top, side):
    qr = QRCode(error_correction=ERROR_CORRECT_M, border=4)
    qr.add_data(identifier, optimize=0)
    matrix = qr.get_matrix()
    pitch = Decimal(side) / len(matrix)
    assert pitch >= 5
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            pixel = (
                left + int(pitch * (x + Decimal("0.5"))),
                top + int(pitch * (y + Decimal("0.5"))),
            )
            assert (page.getpixel(pixel) < 128) == dark, (x, y)


def test_every_qr_module_and_the_quiet_zone_match_the_identifier_alone():
    # 25.5 mm stock gives a 24 mm line and an 8 mm code. The center is 10.25 mm down.
    data = render_pdf(
        stock("25.50", "20.50", named=True), [item()], patient_name="Zz, Qq", demonstration=True
    )
    page = raster(data)
    assert_qr(page, SHORT, 15, 125, 160)
    assert page.crop((15, 125, 36, 285)).getextrema()[0] == 255
    assert page.crop((154, 125, 175, 285)).getextrema()[0] == 255


@pytest.mark.parametrize("width", ["14.11", "16.49", "16.50", "21"])
def test_narrow_qr_stock_stacks_even_when_a_wider_stock_allows_two_columns(width):
    layout = stock(width, "25", kind="container")
    check_stock(layout)
    identifier = "S26-000001-A"
    data = render_pdf(layout, [item(identifier, stain="")])
    [text] = texts(data)
    assert "".join(text.split()) == identifier
    page = raster(data)
    # A centered 7.25 mm QR, with a four-module border above the first finder pattern.
    left = (page.width - 145) // 2
    top = next(y for y in range(page.height) if page.getpixel((left + 22, y)) < 128) - 20
    assert top >= 15
    assert_qr(page, identifier, left, top, 145)


def test_long_slide_stacks_on_stock_that_fits_a_short_number_beside_the_qr():
    layout = stock("24", "32")
    check_stock(layout)
    [text] = texts(render_pdf(layout, [item(LONG, stain="Unstained")]))
    assert "".join(text.split()) == LONG + "Unstained"


@pytest.mark.parametrize(
    "kind,identifier,stain,width,height",
    [
        ("container", "S26-000001-A", "", "14.11", "14.76"),  # number on two lines
        ("container", "S26-000001-A", "", "16.48", "12.01"),
        ("cassette", "S26-000001-A1", "", "17.30", "12.01"),
        ("slide", "S26-000001-A-1", "HE", "18.17", "14.76"),
    ],
)
def test_minimum_stock_includes_room_for_the_printed_number(kind, identifier, stain, width, height):
    layout = stock(width, height, kind=kind)
    check_stock(layout)
    [text] = texts(render_pdf(layout, [item(identifier, stain=stain)]))
    assert "".join(text.split()) == identifier + stain
    for dimension in ("width_mm", "height_mm"):
        smaller = stock(width, height, kind=kind)
        setattr(smaller, dimension, getattr(layout, dimension) - Decimal("0.01"))
        with pytest.raises(ValidationError, match="fit"):
            check_stock(smaller)
        with pytest.raises(ValidationError, match="fit"):
            render_pdf(smaller, [item(identifier, stain=stain)])


@pytest.mark.parametrize("identifier", [SHORT, LONG])
def test_every_code_128_bar_matches_the_identifier_and_keeps_its_size(identifier):
    layout = stock("100.25", "32.50", code="code128", named=True)
    data = render_pdf(layout, [item(identifier)], patient_name="Zzname, Qq", demonstration=True)
    page = raster(data)
    expected = Code128(identifier).build()[0]
    # Bars centered on the stock at 5 pixels per module. Find their first painted row.
    x = (2005 - len(expected) * 5) // 2
    top = next(y for y in range(page.height) if page.getpixel((x + 2, y)) < 128)
    middle = top + 90
    found = "".join(
        "1" if page.getpixel((x + index * 5 + 2, middle)) < 128 else "0"
        for index in range(len(expected))
    )
    assert found == expected
    right = x + 5 * len(expected)
    assert x >= 60 and right + 60 <= page.width
    for bounds in [(x - 60, top, x - 1, top + 180), (right + 2, top, right + 60, top + 180)]:
        assert page.crop(bounds).getextrema()[0] == 255
    # Nine-millimeter bars, allowing one pixel at each edge for rasterization.
    assert page.getpixel((x + 2, top + 178)) < 128
    assert page.getpixel((x + 2, top + 182)) > 245


def test_text_that_does_not_fit_cannot_reach_the_pdf_writer(monkeypatch):
    monkeypatch.setattr(
        pdf, "write_pdf", lambda *_: pytest.fail("A clipped label reached the writer.")
    )
    with pytest.raises(ValidationError, match="fit"):
        render_pdf(stock("25", "12", named=True), [item()], patient_name="Z" * 180)
    # A rigid number is wider than its column even at 6 pt, despite plenty of vertical room.
    with pytest.raises(ValidationError, match="fit"):
        render_pdf(stock("20", "50"), [item(LONG)])
    with pytest.raises(ValidationError, match="wider stock"):
        render_pdf(stock("57", "32", code="code128"), [item(LONG)])
    with pytest.raises(ValidationError, match="fit"):
        render_pdf(stock("50", "9"), [item(LONG)])


def test_unprintable_text_names_only_the_field(caplog):
    hidden = "Zzexample \U0001f7e5"
    with pytest.raises(pdf.UnprintableText) as error:
        render_pdf(stock(named=True), [item()], patient_name=hidden)
    assert error.value.fields == ("the patient's name",)
    assert "Zzexample" not in str(error.value) + caplog.text


def test_no_empty_extra_or_unrequested_labels():
    for items in ([], [item(pages=MAX_PAGES + 1)]):
        with pytest.raises(ValidationError):
            render_pdf(stock(), items)
    for actual, requested in [("", True), ("Zzname", False)]:
        with pytest.raises(ValidationError, match="name setting"):
            render_pdf(stock(named=requested), [item()], patient_name=actual)
    with pytest.raises(ValidationError, match="identifier"):
        render_pdf(stock(), [item(f"{SHORT}\nHE")])
