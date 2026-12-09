"""Image limits across pages and frames, and a bound on their number."""

from io import BytesIO

import pytest
from django.core.exceptions import ValidationError
from PIL import Image

from attachments import inspection
from attachments.inspection import inspect_bytes


def frames(fmt, sizes, mode="L", **options):
    first, *rest = (Image.new(mode, size, "white") for size in sizes)
    data = BytesIO()
    first.save(data, format=fmt, save_all=True, append_images=rest, **options)
    return data.getvalue()


def test_image_limits_apply_to_each_page(monkeypatch):
    monkeypatch.setattr(inspection, "MAX_SIDE", 4)
    with pytest.raises(ValidationError, match="too large in pixels"):
        inspect_bytes("two-pages.tif", frames("TIFF", [(3, 3), (5, 5)]))
    inspect_bytes("two-pages.tif", frames("TIFF", [(3, 3), (4, 4)]))


def test_a_multi_picture_jpeg_is_checked_picture_by_picture(monkeypatch):
    monkeypatch.setattr(inspection, "MAX_SIDE", 40)
    with pytest.raises(ValidationError, match="too large in pixels"):
        inspect_bytes("pair.jpg", frames("MPO", [(30, 20), (50, 40)], mode="RGB"))
    inspect_bytes("pair.jpg", frames("MPO", [(30, 20), (40, 40)], mode="RGB"))


@pytest.mark.parametrize("fmt", ["TIFF", "GIF", "WEBP", "PNG"])
def test_the_number_of_frames_is_bounded(monkeypatch, fmt):
    monkeypatch.setattr(inspection, "MAX_FRAMES", 3)
    # Frames that differ, so an animated format keeps them all.
    many = BytesIO()
    first, *rest = (Image.new("RGB", (8, 8), (shade, 0, 0)) for shade in (0, 60, 120, 180))
    first.save(many, format=fmt, save_all=True, append_images=rest)
    with pytest.raises(ValidationError, match="at most 3 pages or frames"):
        inspect_bytes(f"many.{fmt.lower()}", many.getvalue())
    few = BytesIO()
    first.save(few, format=fmt, save_all=True, append_images=rest[:2])
    inspect_bytes(f"few.{fmt.lower()}", few.getvalue())


def test_pixels_of_all_frames_together_are_bounded(monkeypatch):
    monkeypatch.setattr(inspection, "MAX_TOTAL_DECODED_PIXELS", 100)
    with pytest.raises(ValidationError, match="too large in pixels"):
        inspect_bytes("pages.tif", frames("TIFF", [(8, 8), (8, 8)]))
    inspect_bytes("pages.tif", frames("TIFF", [(8, 8), (6, 6)]))


def test_a_damaged_later_page_is_refused():
    whole = frames("TIFF", [(8, 8), (64, 64)])
    with Image.open(BytesIO(whole)) as image:
        image.seek(1)
        second_page_strip = image.tile[0][2]
    damaged = whole[:second_page_strip] + whole[second_page_strip + 1024 :]
    with pytest.raises(ValidationError):
        inspect_bytes("damaged.tif", damaged)
