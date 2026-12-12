"""Neighbours of review round 1's printing findings (SO01, SO08, SO13): a character the PDF cannot
draw is refused naming its field, in every field the report prints; long unbroken values stay on
the paper wherever they are printed; the signature and the end line stay together. Synthetic data
only."""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from cases.tests.conftest import PASSWORD
from core import pdf
from reports import render
from reports.render import Unprintable, printed_fields, render_html, render_pdf
from reports.tests.conftest import nothing_signed, seen_by, sign
from reports.tests.test_render import content, page_texts

MARK = "\ue000"  # a private-use character, standing for one no font draws


def placed(field):
    """`content()` with MARK in the value of `field` (a printed_fields label)."""
    source = content(diagnoses=2)
    source["diagnoses"][0]["comment"] = "Synthetic comment."
    place = {
        "the laboratory's name": lambda: source["laboratory"].update(name=f"Lab {MARK}"),
        "the laboratory's address": lambda: source["laboratory"].update(address=[f"1 {MARK} Way"]),
        "the patient's name": lambda: source["patient"].update(given_names=f"Q{MARK}"),
        "the patient's identifier": lambda: source["patient"]["identifier"].update(issuer=MARK),
        "the patient's sex": lambda: source["patient"].update(sex=f"Female {MARK}"),
        "the client": lambda: source["client"].update(site=f"North {MARK}"),
        "the ordering clinician": lambda: source.update(clinician=f"Rowan {MARK}"),
        "the diagnosis of part A": lambda: source["diagnoses"][0].update(diagnosis=MARK),
        "the comment on part A": lambda: source["diagnoses"][0].update(comment=MARK),
        "the microscopic description of part B": lambda: source["diagnoses"][1].update(
            microscopic=MARK
        ),
        "part B's source": lambda: source["parts"][1].update(site=f"Skin {MARK}"),
        "part A's gross description": lambda: source["parts"][0].update(gross=MARK),
        "the clinical history": lambda: source["case"].update(clinical_history=MARK),
        "the signer's name": lambda: source["signature"]["signer"].update(name=f"Avery {MARK}"),
    }
    place[field]()
    return source


FIELDS = [
    "the laboratory's name",
    "the laboratory's address",
    "the patient's name",
    "the patient's identifier",
    "the patient's sex",
    "the client",
    "the ordering clinician",
    "the diagnosis of part A",
    "the comment on part A",
    "the microscopic description of part B",
    "part B's source",
    "part A's gross description",
    "the clinical history",
    "the signer's name",
]


@pytest.mark.parametrize("field", FIELDS)
def test_a_character_no_font_draws_is_named_by_its_field(monkeypatch, field):
    """Decided from the served faces before rendering (round 2): nothing is rendered."""

    def never(html, **kwargs):
        raise AssertionError("rendered a document with a character no face holds")

    monkeypatch.setattr(render, "render_document", never)
    source = placed(field)
    assert MARK in render_html(source)  # the template prints this field
    with pytest.raises(Unprintable) as refused:
        render_pdf(source)
    assert refused.value.fields == (field,)
    assert MARK not in str(refused.value)


def test_every_printed_value_is_a_named_field():
    source = content(diagnoses=2)
    printed = " ".join(text for _, text in printed_fields(source))
    html = render_html(source)
    for label, text in printed_fields(source):
        assert label and text is not None
    for value in ("Example Pathology Laboratory", "Zzrenderfamily", "ZZ-77", "Rowan Examplar"):
        assert value in printed and value in html


@pytest.mark.django_db
def test_the_sign_out_refuses_naming_the_field_and_signs_nothing(signer, drafted, monkeypatch):
    def unprintable(fields, **kwargs):
        raise pdf.UnprintableText(["the patient's name"])

    monkeypatch.setattr(render, "check_printable", unprintable)
    with pytest.raises(ValidationError) as refused:
        sign(signer, drafted)
    assert refused.value.code == "unprintable"
    said = " ".join(refused.value.messages)
    assert "the patient's name" in said and "Zzcasefamily" not in said
    assert refused.value.__cause__ is None
    assert nothing_signed()


@pytest.mark.django_db
def test_the_redrawn_sign_page_keeps_the_field_named(client, signer, drafted, monkeypatch):
    def unprintable(fields, **kwargs):
        raise pdf.UnprintableText(["the patient's name"])

    monkeypatch.setattr(render, "check_printable", unprintable)
    client.force_login(signer)
    response = client.post(
        reverse("reports:sign", args=[drafted.pk]),
        {"seen": seen_by(signer, drafted), "confirm_password": PASSWORD},
    )
    assert response.status_code == 200 and nothing_signed()
    page = response.content.decode()
    assert "cannot print a character in the patient&#x27;s name" in page


@pytest.mark.parametrize(
    "field",
    ["client", "clinician", "identifier", "patient", "diagnosis", "gross", "history", "number"],
)
def test_every_other_long_value_stays_on_the_paper(renderer, field):
    from weasyprint.formatting_structure.boxes import TextBox

    source = content()
    token = "Invented" + "W" * 110
    if field == "client":
        source["client"]["name"] = token
    elif field == "clinician":
        source["clinician"] = token
    elif field == "identifier":
        source["patient"]["identifier"]["issuer"] = token
    elif field == "patient":
        source["patient"]["family_name"] = token
    elif field == "diagnosis":
        source["diagnoses"][0]["diagnosis"] = token
    elif field == "gross":
        source["parts"][0]["gross"] = token
    elif field == "history":
        source["case"]["clinical_history"] = token
    else:
        source["case"]["number"] = token
    for page in pdf.layout(render_html(source)).pages:
        width = page._page_box.margin_width()
        for box in page._page_box.descendants():
            if isinstance(box, TextBox):
                assert 0 <= box.position_x and box.position_x + box.width <= width + 0.5, field


@pytest.mark.parametrize("diagnoses", [1, 2, 3, 4, 5])
def test_the_end_line_is_never_alone_on_a_page(renderer, diagnoses):
    pages = page_texts(pdf.layout(render_html(content(diagnoses=diagnoses))))
    assert "End of report S26-000123-R1" in pages[-1]
    assert "Signed out by Avery Example" in pages[-1]
