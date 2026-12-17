"""A version's PDF (reports.render) and how the report shows dates (reports.content.
laboratory_display). The PDF is drawn from the content alone: every page carries the case number
and "Page N of M", the report ends with its end line, values are text, and nothing is fetched.
The layout tests need WeasyPrint's libraries (the `renderer` fixture). Synthetic data only."""

import socket
from datetime import UTC, datetime

import pytest

from core import pdf
from reports.content import laboratory_display, local_instant, signed
from reports.render import presentation, render_html, render_pdf

LONG = "Sections show a proliferation of bland spindle cells. " * 60


def content(*, diagnoses=1, text="Dermatofibroma.", demonstration=False, **patient):
    """A signed document as reports.content builds it, invented throughout."""
    parts = [
        {
            "designator": chr(65 + index),
            "site": f"Skin, site {index + 1}",
            "laterality": "Left" if index == 0 else "",
            "gross": f"Received in formalin, piece {index + 1}.",
        }
        for index in range(diagnoses)
    ]
    body = {
        "format": "pl.report/1",
        "version": {"number": "S26-000123-R1", "sequence": 1, "kind": "original"},
        "laboratory": {"name": "Example Pathology Laboratory", "address": ["1 Example Way"]},
        "case": {
            "number": "S26-000123",
            "demonstration": demonstration,
            "collected_on": "2026-03-07",
            "collected_time": "09:15:00",
            # As reports.content.build records it: in the laboratory's zone at the time.
            "received_at": local_instant(datetime(2026, 3, 8, 14, 5, tzinfo=UTC)),
            "clinical_history": "Enlarging lesion.",
        },
        "patient": {
            "number": "PT-000042",
            "family_name": "Zzrenderfamily",
            "given_names": "Qqrendergiven",
            "identifier": {"scheme": "Medical record number", "issuer": "", "value": "ZZ-77"},
            "sex": "Female",
            "age": {"value": 54, "unit": "years", "estimated": False},
            "demonstration": demonstration,
            **patient,
        },
        "client": {"name": "Example Dermatology Clinic", "site": "North office"},
        "clinician": "Rowan Examplar, MD",
        "parts": parts,
        "diagnoses": [
            {"parts": [part["designator"]], "diagnosis": text, "microscopic": LONG, "comment": ""}
            for part in parts
        ],
    }
    return signed(
        body,
        signer_id=7,
        signer_name="Avery Example",
        signed_at=datetime(2026, 3, 9, 15, 30, tzinfo=UTC),
    )


def _texts(box, found):
    from weasyprint.formatting_structure import boxes

    if isinstance(box, boxes.TextBox):
        found.append(box.text)
    for child in getattr(box, "children", ()):
        _texts(child, found)
    return found


def page_texts(document):
    """The text of each laid-out page, its margin boxes (running header, page counter) included."""
    return [" ".join(" ".join(_texts(page._page_box, [])).split()) for page in document.pages]


def test_every_page_carries_the_case_number_and_its_page_of_all(renderer):
    texts = page_texts(pdf.layout(render_html(content(diagnoses=4))))
    assert len(texts) >= 3
    for number, text in enumerate(texts, start=1):
        assert "S26-000123" in text and "S26-000123-R1" in text
        assert f"Page {number} of {len(texts)}" in text
        assert "Example Pathology Laboratory" in text


def test_the_report_ends_with_its_end_line_on_the_last_page(renderer):
    texts = page_texts(pdf.layout(render_html(content(diagnoses=4))))
    assert [text.count("End of report S26-000123-R1") for text in texts] == [0] * (
        len(texts) - 1
    ) + [1]
    assert "Signed out by Avery Example" in texts[-1]


def test_the_report_names_what_the_content_holds(renderer):
    text = " ".join(page_texts(pdf.layout(render_html(content(text="Benign nevus.")))))
    for expected in (
        "Zzrenderfamily, Qqrendergiven",
        "PT-000042",
        "Medical record number: ZZ-77",
        "Female",
        "54 years",
        "Example Dermatology Clinic, North office",
        "Rowan Examplar, MD",
        "2026-03-07 09:15",
        "A. Skin, site 1 (Left)",
        "Benign nevus.",
        "Enlarging lesion.",
    ):
        assert expected in text, expected


def test_a_demonstration_record_is_marked_on_every_page(renderer):
    texts = page_texts(pdf.layout(render_html(content(diagnoses=4, demonstration=True))))
    assert all("Demonstration record" in text for text in texts)
    assert "S26-000123 (demonstration)" in texts[0]
    assert "(demonstration)" in texts[0].split("Patient number")[0]
    assert "Patient number PT-000042 (demonstration)" in texts[0]


def _boxes(box, found):
    found.append(box)
    for child in getattr(box, "children", ()):
        _boxes(child, found)
    return found


def test_a_long_unbroken_word_stays_on_the_page(renderer):
    document = pdf.layout(render_html(content(text="Z" * 600, identifier=None)))
    for page in document.pages:
        width = page._page_box.margin_width()
        for box in _boxes(page._page_box, []):
            assert box.position_x + box.margin_width() <= width + 0.5, type(box).__name__


def test_values_are_text_never_markup():
    hostile = '<b>bold</b></style><img src="https://example.invalid/x.png">'
    html = render_html(content(text=hostile))
    assert "<b>bold</b>" not in html and "&lt;b&gt;bold&lt;/b&gt;" in html
    assert 'src="https://example.invalid' not in html


def test_the_pdf_fetches_nothing_and_is_a_pdf(renderer, monkeypatch):
    attempts = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise OSError("tests make no network connections")

    monkeypatch.setattr(socket, "create_connection", refuse)
    data = render_pdf(content(text='<img src="https://example.invalid/x.png">'))
    assert data.startswith(b"%PDF-") and not attempts


def test_a_name_or_identifier_left_out_is_said_so():
    shown = presentation(content(family_name="", given_names="", identifier=None, age=None))
    assert shown["patient_label"] == "No name recorded"
    assert shown["identifier"] is None and shown["age"] == ""


# --- Dates, in the laboratory's time zone -------------------------------------------------------


def test_a_day_and_a_time_of_day_are_shown_as_recorded(settings):
    settings.TIME_ZONE = "Asia/Kolkata"
    assert laboratory_display("2026-03-07") == "2026-03-07"
    assert laboratory_display("09:15:00") == "09:15"
    assert laboratory_display("") == laboratory_display(None) == ""


@pytest.mark.parametrize(
    ("zone", "instant", "shown"),
    [
        ("America/New_York", "2026-01-15T14:05:00+00:00", "2026-01-15 09:05 (UTC-05:00)"),
        ("America/New_York", "2026-07-15T14:05:00+00:00", "2026-07-15 10:05 (UTC-04:00)"),
        ("Europe/Berlin", "2026-12-31T23:30:00+00:00", "2027-01-01 00:30 (UTC+01:00)"),
        ("Asia/Kolkata", "2026-03-08T14:05:00.123456+00:00", "2026-03-08 19:35 (UTC+05:30)"),
    ],
)
def test_an_instant_is_shown_in_the_laboratorys_zone_with_its_offset(
    settings, zone, instant, shown
):
    settings.TIME_ZONE = zone
    recorded = local_instant(datetime.fromisoformat(instant))
    assert laboratory_display(recorded) == shown
    # As recorded, whatever the zone is when it is shown again (review round 1, SO09).
    settings.TIME_ZONE = "Pacific/Auckland"
    assert laboratory_display(recorded) == shown


def test_two_instants_in_a_repeated_hour_never_read_the_same(settings):
    settings.TIME_ZONE = "America/New_York"
    first = laboratory_display(local_instant(datetime(2026, 11, 1, 5, 30, tzinfo=UTC)))
    second = laboratory_display(local_instant(datetime(2026, 11, 1, 6, 30, tzinfo=UTC)))
    assert first == "2026-11-01 01:30 (UTC-04:00)" and second == "2026-11-01 01:30 (UTC-05:00)"


# --- A signed version's own PDF -----------------------------------------------------------------


@pytest.mark.django_db
def test_a_signed_versions_pdf_is_its_content_laid_out(renderer, signer, drafted, identified):
    """The stored content of a real sign-out, laid out as its PDF was: the laboratory's name and
    address, the case number and "Page N of M" on every page, the end line, the signing time the
    version states, and dates in the laboratory's zone with no format of one country."""
    import json

    from reports.models import ReportVersion
    from reports.tests.conftest import sign

    sign(signer, drafted)
    version = ReportVersion.objects.with_content().get()
    texts = page_texts(pdf.layout(render_html(json.loads(version.content))))
    first = texts[0]
    assert "Example Pathology Laboratory" in first
    for line in ("1 Example Way", "Exampleton, Example Region EX1 2PL", "Exampleland"):
        assert line in first
    for number, text in enumerate(texts, start=1):
        assert drafted.number in text and f"Page {number} of {len(texts)}" in text
    assert f"End of report {version.number}" in texts[-1]
    signed_at = laboratory_display(json.loads(version.content)["signature"]["signed_at"])
    assert signed_at == laboratory_display(local_instant(version.signed_at))
    assert f"at {signed_at}" in " ".join(texts)
    assert "Demonstration" not in " ".join(texts)
