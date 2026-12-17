"""Independent field boundaries, running matter and accent guidance for the composed PDF.

Review round 5, the reviewer's module adopted (SO20, SO21): a letter is one character, so a
letter and an accent left over once composed are refused, naming the field."""

import json
import subprocess
import unicodedata
from copy import deepcopy

import pytest
from django.conf import settings

from reports.render import Unprintable, render_pdf
from reports.services import UNPRINTABLE
from reports.tests.conftest import poppler_program
from reports.tests.test_render import content


def read_pdf(data, mode):
    output = subprocess.check_output([poppler_program("pdftotext"), mode, "-", "-"], input=data)
    return [page for page in output.decode().split("\f") if page.strip()]


def nfd(value):
    return unicodedata.normalize("NFD", value)


def report_with_distinct_fields():
    # The labels let us check adjacent identifier elements, multiple address lines,
    # the three copies of a part heading, the running header and the signature independently.
    words = {
        "Lab": "Zǻva",
        "Street": "Céline",
        "Town": "Aǐra",
        "Family": "Řúna",
        "Given": "Nệra",
        "Scheme": "Élan",
        "Issuer": "Ďara",
        "Identifier": "Őrin",
        "Sex": "Ŭla",
        "Client": "Ğen",
        "Office": "Sūna",
        "Clinician": "Ǹara",
        "Site": "Čan",
        "Gross": "Áran",
        "Diagnosis": "Μένι",
        "Microscopic": "Йора",
        "Comment": "Żena",
        "History": "Éra",
        "Signer": "Ōran",
    }

    def field(label):
        return label + "[" + nfd(words[label]) + "]"

    doc = content()
    doc["laboratory"].update(name=field("Lab"), address=[field("Street"), field("Town")])
    doc["patient"].update(
        family_name=field("Family"),
        given_names=field("Given"),
        identifier={
            "scheme": field("Scheme"),
            "issuer": field("Issuer"),
            "value": field("Identifier"),
        },
        sex=field("Sex"),
        age={"value": 4, "unit": "days", "estimated": True},
    )
    doc["client"].update(name=field("Client"), site=field("Office"))
    doc["clinician"] = field("Clinician")
    doc["parts"][0].update(site=field("Site"), gross=field("Gross"))
    doc["diagnoses"][0].update(
        diagnosis=field("Diagnosis"), microscopic=field("Microscopic"), comment=field("Comment")
    )
    doc["case"].update(
        clinical_history=field("History") + "\n" + "\n".join(["Invented observation."] * 82),
        collected_on="2026-03-08",
        collected_time="08:15:00",
        received_at="2026-03-08T08:17:00.000000+05:45",
    )
    doc["signature"].update(signed_at="2026-03-10T09:03:00.000000+05:45")
    doc["signature"]["signer"]["name"] = field("Signer")
    return doc, words


@pytest.fixture(scope="module")
def printed_fields_report():
    doc, words = report_with_distinct_fields()
    original = deepcopy(doc)
    issued = render_pdf(doc)
    assert original == doc
    return issued, words


@pytest.mark.parametrize("mode", ["-layout", "-raw"])
def test_each_composed_value_reaches_its_own_report_field_including_header_and_signature(
    renderer, printed_fields_report, mode
):
    issued, words = printed_fields_report
    pages = read_pdf(issued, mode)
    assert len(pages) > 1
    text = "\n".join(pages)
    for label, word in words.items():
        printed = f"{label}[{word}]"
        expected = {"Lab": len(pages) + 1, "Site": 3}.get(label, 1)
        assert text.count(printed) == expected, (label, printed, mode)
    for number, page in enumerate(pages, 1):
        assert f"Lab[{words['Lab']}]" in page
        assert "S26-000123" in page and "S26-000123-R1" in page
        assert f"Page {number} of {len(pages)}" in page
    assert f"Signer[{words['Signer']}]" in pages[-1]
    assert "End of report S26-000123-R1" in pages[-1]
    # Poppler may omit a visual gap immediately before the UTC offset in raw order.
    compact = "".join(text.split())
    for generated in (
        "PT-000042",
        "4 days (estimated)",
        "2026-03-08 08:15",
        "2026-03-08 08:17 (UTC+05:45)",
        "2026-03-10 09:03 (UTC+05:45)",
        "(Left)",
    ):
        assert "".join(generated.split()) in compact


def test_one_field_cannot_supply_a_base_letter_to_the_next_field():
    doc = content(family_name="Example", given_names="\u0301", sex="Example")
    doc["laboratory"]["address"] = ["Example", "\u0301"]
    doc["patient"]["identifier"].update(scheme="Example", issuer="\u0301")
    doc["client"].update(name="Example", site="\u0301")
    doc["diagnoses"][0].update(diagnosis="Example", comment="\u0301")
    doc["signature"]["signer"]["name"] = "\u0301"
    with pytest.raises(Unprintable) as error:
        render_pdf(doc)
    assert error.value.fields == (
        "the laboratory's address",
        "the patient's name",
        "the patient's identifier",
        "the client",
        "the comment on part A",
        "the signer's name",
    )


def test_a_composed_letter_with_an_accent_left_over_is_refused():
    typed = "O\u0323\u0300larina"
    assert unicodedata.normalize("NFC", typed).startswith("\u1ecc\u0300")
    doc = content(family_name="Invented", given_names=typed)
    with pytest.raises(Unprintable) as refused:
        render_pdf(doc)
    assert refused.value.fields == ("the patient's name",)
    assert doc["patient"]["given_names"] == typed


def test_sign_out_help_distinguishes_remaining_marks_from_accents_already_on_the_letter():
    help_doc = json.loads((settings.BASE_DIR / "docs/pages/reports/sign.json").read_text())
    scripts = next(
        item["description"]
        for section in help_doc["sections"]
        for item in section["items"]
        if item["label"] == "Scripts the report prints"
    )
    workflow = (settings.BASE_DIR / "docs/workflows.md").read_text()
    # O + dot below + grave composes to Ọ and a separate grave: refused for the grave left over,
    # not for having two accents (a letter typed with its accents apart prints when they compose).
    wrong_condition = "a letter with two or more accents that has no single character of its own"
    for instructions in (scripts, workflow):
        assert wrong_condition not in " ".join(instructions.split())


def test_operator_refusal_distinguishes_spacing_accents_that_print_on_their_own(renderer):
    allowed = "˘ ˙ ˛ ΄"
    doc = content(given_names=allowed)
    assert allowed in read_pdf(render_pdf(doc), "-layout")[0]
    message = UNPRINTABLE.format(fields="the patient's name")
    assert "each accent on a letter" not in message
