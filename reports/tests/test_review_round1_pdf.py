"""Independent checks of signed report content and the shared renderer, using invented records
(review round 1: SO01, SO06, SO08, SO09, SO13)."""

import json
import logging
import shutil
import subprocess

import pytest
from django.core.exceptions import ValidationError

from core import pdf
from reports.models import ReportVersion
from reports.render import presentation, render_html, render_pdf
from reports.tests.conftest import nothing_signed, sign
from reports.tests.test_render import content, page_texts


def test_emitted_pdf_identifies_grouped_parts_and_issues_a_complete_report(renderer, settings):
    extractor = shutil.which("pdftotext")
    if extractor is None:
        pytest.skip("Poppler pdftotext is needed to inspect the finished file")
    settings.TIME_ZONE = "Asia/Kathmandu"
    source = content(diagnoses=2, demonstration=True)
    source["parts"][1]["laterality"] = "Right"
    source["patient"]["age"] = {"value": 0, "unit": "days", "estimated": True}
    source["patient"]["identifier"] = {
        "scheme": "Example number",
        "issuer": "Example North",
        "value": "Q-04-B",
    }
    source["diagnoses"] = [
        {
            "parts": ["A", "B"],
            "diagnosis": "First invented line.\nSecond invented line <2 mm.",
            "microscopic": "Invented observation for both parts.",
            "comment": "Invented comment for both parts.",
        }
    ]

    text = subprocess.check_output(
        [extractor, "-layout", "-", "-"], input=render_pdf(source)
    ).decode("utf-8")
    pages = [page for page in text.split("\f") if page.strip()]
    assert len(pages) >= 1
    for index, page in enumerate(pages, start=1):
        assert "Example Pathology Laboratory" in page
        assert "Case S26-000123 (demonstration)" in page
        assert "Report S26-000123-R1" in page
        assert "Demonstration record: invented data" in page
        assert f"Page {index} of {len(pages)}" in page
    assert text.count("End of report S26-000123-R1") == 1
    assert "End of report S26-000123-R1" in pages[-1]

    flat = " ".join(text.split())
    for expected in (
        "1 Example Way",
        "Zzrenderfamily, Qqrendergiven (demonstration)",
        "PT-000042 (demonstration)",
        "Example number (Example North): Q-04-B",
        "Sex Female",
        "Age at collection 0 days (estimated)",
        "Example Dermatology Clinic, North office",
        "Rowan Examplar, MD",
        "Collected 2026-03-07 09:15",
        "Received 2026-03-08 19:50 (UTC+05:45)",
        "A, B. Skin, site 1 (Left); Skin, site 2 (Right)",
        "Comment: Invented comment for both parts.",
        "Invented observation for both parts.",
        "A. Skin, site 1 (Left) Received in formalin, piece 1.",
        "B. Skin, site 2 (Right) Received in formalin, piece 2.",
        "Enlarging lesion.",
        "Signed out by Avery Example at 2026-03-09 21:15 (UTC+05:45).",
    ):
        assert expected in flat
    assert "First invented line.\nSecond invented line <2 mm." in text


@pytest.mark.django_db
def test_an_original_cannot_be_issued_without_the_performing_address(lab, signer, drafted):
    for field in ("address_line1", "address_line2", "city", "region", "postal_code", "country"):
        setattr(lab, field, "")
    lab.save()
    assert not lab.address_lines
    with pytest.raises(ValidationError):
        sign(signer, drafted)
    assert nothing_signed()


@pytest.mark.django_db
def test_displayed_receipt_and_signature_do_not_change_after_issue(signer, drafted, settings):
    settings.TIME_ZONE = "America/New_York"
    sign(signer, drafted)
    frozen = json.loads(ReportVersion.objects.with_content().get().content)
    issued = presentation(frozen)
    settings.TIME_ZONE = "Pacific/Auckland"
    reopened = presentation(frozen)
    assert (reopened["received"], reopened["signed_at"]) == (
        issued["received"],
        issued["signed_at"],
    )


@pytest.mark.parametrize("field", ["source", "signer", "address", "laboratory"])
def test_accepted_source_and_identity_text_fits_on_paper(renderer, field):
    from weasyprint.formatting_structure.boxes import TextBox

    source = content()
    source["diagnoses"][0]["microscopic"] = ""
    # A single entered token. All four public fields accept at least this many characters.
    token = "Invented" + "W" * 110
    if field == "source":
        source["parts"][0]["site"] = token
    elif field == "signer":
        source["signature"]["signer"]["name"] = token
    elif field == "address":
        source["laboratory"]["address"] = [token]
    else:
        source["laboratory"]["name"] = token

    for page in pdf.layout(render_html(source)).pages:
        width = page._page_box.margin_width()
        for box in page._page_box.descendants():
            if isinstance(box, TextBox):
                assert 0 <= box.position_x and box.position_x + box.width <= width + 0.5, field


def test_signer_and_end_marker_stay_together_in_a_multipage_demonstration_report(renderer):
    source = content(diagnoses=3, demonstration=True)
    source["diagnoses"][0]["diagnosis"] = "Synthetic finding A.\nSecond sentence on a new line."
    source["diagnoses"][0]["comment"] = "Synthetic interpretation."
    source["parts"][0]["site"] = "Fictional forearm site"
    source["patient"]["age"] = {"value": 1, "unit": "months", "estimated": True}
    pages = page_texts(pdf.layout(render_html(source)))
    assert len(pages) > 1
    assert "End of report S26-000123-R1" in pages[-1]
    assert "Signed out by Avery Example" in pages[-1]


def test_a_required_vendored_face_with_no_font_data_fails_closed(renderer):
    resources = pdf.resources()
    regular = pdf.FONT_URL_PREFIX + pdf.FONTS[0]
    resources[regular] = (b"", "font/woff2")
    with pytest.raises(pdf.RenderError):
        pdf.render_document("<p>Invented specimen</p>", allowed=resources)


def test_renderer_refuses_output_when_a_character_could_only_be_drawn_as_a_box(renderer):
    # Round 2 (SO01): what the document holds decides, never the renderer's message. A written
    # document whose face drew a box for a character (WeasyPrint keeps it on the face) fails,
    # whatever the renderer said or whether a log heard it.
    class Face:
        family = "Report DejaVu Sans"
        missing = {ord("X"): 9000}

    class DocumentWithMissingGlyph:
        fonts = {1: Face()}

        def write_pdf(self):
            logging.getLogger("weasyprint").warning(
                '.notdef glyph rendered for Unicode string unsupported by fonts: "%s" (U+%04X)',
                "X",
                ord("X"),
            )
            return b"%PDF-1.7\n"

    with pytest.raises(pdf.RenderError):
        pdf.write_pdf(DocumentWithMissingGlyph())
