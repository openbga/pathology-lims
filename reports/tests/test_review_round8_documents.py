"""A page the glyph check cannot read fails the check, whichever other pages hold the rows (review
round 8, SO23: the reviewer's case from test_review_eighth_documents.py adopted; its other cases
need tools this suite does not install, PyMuPDF and qpdf). All text is invented."""

from core import pdf
from reports import proof
from reports.tests.conftest import *  # noqa: F403 - the renderer fixture
from reports.tests.conftest import poppler_program
from reports.tests.test_review_round7_glyphs import ascii85_page

FIRST = [(65, 400, "A")]


def test_page_with_unreadable_cover_is_reported_even_when_the_specimen_can_be_read(renderer):
    import subprocess

    # A cover preceding the specimen is part of the same print job; its content is written with a
    # filter the reader does not decode (ASCII85), which Poppler reads.
    html = proof.document(FIRST).replace(
        "<body>", "<body><p style='break-after:page'>Cover sheet</p>"
    )
    data = pdf.layout(html).write_pdf(finisher=ascii85_page)
    text = subprocess.check_output(
        [poppler_program("pdftotext"), "-raw", "-", "-"], input=data
    ).decode()
    assert "Cover sheet" in text and not proof.misprinted(text, FIRST)
    assert proof.misdrawn(data, FIRST)
