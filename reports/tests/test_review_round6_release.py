"""Independent sign-out and PDF checks using invented fields and records.

Review round 6, the reviewer's module adopted (SO20): no glyph substitution in the report."""

import json
import random
import re
import subprocess
import unicodedata as ud

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError

from catalog.models import SexValue
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation, IdentifierScheme
from core.pdf import ACCEPTED, UnprintableText, check_printable
from histology.services import gross_part
from histology.tests.helpers import accession_case
from patients.services import add_identifier, create_patient
from reports import content as document
from reports.models import ReportFile, ReportVersion
from reports.render import render_pdf
from reports.tests.conftest import nothing_signed, part_ids, poppler_program, sign
from reports.tests.test_render import content
from signout.diagnosis import save_diagnosis
from signout.services import assign_case


def extract(pdf, mode):
    result = subprocess.check_output([poppler_program("pdftotext"), mode, "-", "-"], input=pdf)
    return result.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("identifier,description", [("R7|v2", "↓"), ("R7↓2", "|v")])
def test_issued_identifier_and_diagnosis_retain_their_distinct_spellings(
    renderer, signer, drafted, mrn, supervisor, identifier, description
):
    add_identifier(
        actor=supervisor,
        patient_id=drafted.patient_id,
        scheme=mrn.pk,
        issuer="Review laboratory",
        value=identifier,
    )
    draft = drafted.diagnoses.order_by("id").first()
    narrative = f"Direction [{description}] recorded."
    save_diagnosis(
        actor=signer,
        case_id=drafted.pk,
        parts=part_ids(drafted)[:1],
        diagnosis_id=draft.pk,
        expected_revision=draft.revision,
        text=narrative,
    )
    issued = sign(signer, drafted)
    frozen = json.loads(ReportVersion.objects.with_content().get(pk=issued.pk).content)
    assert frozen["patient"]["identifier"]["value"] == identifier
    assert frozen["diagnoses"][0]["diagnosis"] == narrative
    file = bytes(ReportFile.objects.with_pdf().get(version_id=issued.pk).pdf)
    found = {}
    for mode in ("-raw", "-layout"):
        text = extract(file, mode)
        found[mode] = (
            re.search(r"Review laboratory\):\s*(\S+)", text)[1],
            re.search(r"Direction \[(.*?)\] recorded\.", text)[1],
        )
    assert found == dict.fromkeys(found, (identifier, description))


# Inject one source value where the sign-out's locked facts become a signed document.
# This also covers constrained/generated fields whose ordinary inputs cannot carry a mark.
# The real preview claim, preflight, refusal and transaction are used for each attempt.
FIELDS = [
    ("laboratory.name", "the laboratory's name"),
    ("laboratory.address.0", "the laboratory's address"),
    ("case.number", "the case number"),
    ("patient.number", "the patient number"),
    ("patient.family_name", "the patient's name"),
    ("patient.given_names", "the patient's name"),
    ("patient.identifier.scheme", "the patient's identifier"),
    ("patient.identifier.issuer", "the patient's identifier"),
    ("patient.identifier.value", "the patient's identifier"),
    ("patient.sex", "the patient's sex"),
    ("client.name", "the client"),
    ("client.site", "the client"),
    ("clinician", "the ordering clinician"),
    ("diagnoses.0.diagnosis", "the diagnosis of part A"),
    ("diagnoses.0.comment", "the comment on part A"),
    ("diagnoses.0.microscopic", "the microscopic description of part A"),
    ("parts.0.site", "part A's source"),
    ("parts.0.laterality", "part A's source"),
    ("parts.0.gross", "part A's gross description"),
    ("case.clinical_history", "the clinical history"),
    ("signature.signer.name", "the signer's name"),
]


@pytest.mark.django_db
def test_service_refuses_the_old_marked_pair_in_each_printed_field(
    signer, drafted, identified, monkeypatch
):
    marker = "AnἨ\u0323la, AnἈ\u0323la"
    assert ud.is_normalized("NFC", marker)
    make_document = document.signed
    for path, label in FIELDS:
        # Each field is an independent signing attempt, as in the fresh_limits fixture.
        cache.clear()

        def marked_document(*args, field_path=path, **kwargs):
            signed = make_document(*args, **kwargs)
            row = signed
            keys = [int(key) if key.isdigit() else key for key in field_path.split(".")]
            for key in keys[:-1]:
                row = row[key]
            row[keys[-1]] = marker
            return signed

        with monkeypatch.context() as temporary:
            temporary.setattr(document, "signed", marked_document)
            with pytest.raises(ValidationError) as error:
                sign(signer, drafted)
        assert error.value.code == "unprintable", path
        message = " ".join(error.value.messages)
        assert label in message and marker not in message, path
        assert nothing_signed(), path


@pytest.mark.django_db
def test_marked_values_on_the_real_source_records_name_all_affected_fields(
    signer, supervisor, accessioner, assistant, accession_args, punch, formalin, lab
):
    value = "AnἨ\u0323la, AnἈ\u0323la"
    lab.name = lab.address_line1 = value
    lab.save(update_fields=["name", "address_line1"])
    signer.first_name = value
    signer.save(update_fields=["first_name"])
    sex = SexValue.objects.create(code="REV", name=value)
    scheme = IdentifierScheme.objects.create(kind="patient", code="REV", name=value)
    patient = create_patient(
        actor=supervisor,
        family_name=value,
        given_names=value,
        sex=sex,
        identifiers=[(scheme, value, value)],
    )
    clinic = Client.objects.create(name=value, account_number="REV", email="office@review.invalid")
    site = ClientSite.objects.create(client=clinic, code="REV", name=value)
    clinician = Clinician.objects.create(family_name=value, given_names=value)
    ClinicianAffiliation.objects.create(clinician=clinician, client=clinic)
    case = accession_case(
        actor=accessioner,
        **accession_args(
            patient=patient,
            client=clinic,
            site=site,
            ordering_clinician=clinician,
            clinical_history=value,
            parts=[{"site_text": value, "procedure": punch, "fixative": formalin}],
        ),
    )
    part = case.parts.get()
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description=value,
        submission="none",
        tissue_kept=True,
        blocks=[],
    )
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    save_diagnosis(
        actor=signer,
        case_id=case.pk,
        parts=[part.pk],
        text=value,
        microscopic=value,
        comment=value,
    )
    with pytest.raises(ValidationError) as error:
        sign(signer, case)
    assert error.value.code == "unprintable"
    message = " ".join(error.value.messages)
    variable_fields = {label for _, label in FIELDS} - {"the case number", "the patient number"}
    assert all(label in message for label in variable_fields), message
    assert value not in message and nothing_signed()


def short_report(history):
    data = content(text="Invented description.")
    data["diagnoses"][0]["microscopic"] = ""
    data["case"]["clinical_history"] = history
    return render_pdf(data)


def test_every_unicode_mark_left_after_nfc_is_refused_at_the_pdf_boundary():
    fields = []
    for point in range(0x110000):
        char = chr(point)
        if ud.category(char).startswith("M"):
            assert point not in ACCEPTED
            value = ud.normalize("NFC", char)
            if any(ud.category(item).startswith("M") for item in value):
                fields.append((f"field {point:06X}", value))
    with pytest.raises(UnprintableText) as error:
        check_printable(fields)
    assert error.value.fields == tuple(label for label, _ in fields)


def test_nonspace_neighbors_in_forward_reverse_and_shuffled_orders(renderer):
    chars = sorted(chr(p) for p in ACCEPTED if ud.category(chr(p)) != "Zs")
    chunks = []
    for order in range(4):
        letters = chars.copy()
        if order == 1:
            letters.reverse()
        if order >= 2:
            random.Random(order).shuffle(letters)
        chunks.extend("".join(letters[i : i + 9]) for i in range(0, len(letters), 9))
    history = "\n".join(f"B{i:04}Z{value}ZE{i:04}B" for i, value in enumerate(chunks))
    pdf = short_report(history)
    expected = {i: ud.normalize("NFC", value) for i, value in enumerate(chunks)}
    for mode in ("-raw", "-layout"):
        text = "".join(extract(pdf, mode).split())
        found = {int(i): value for i, value in re.findall(r"B(\d{4})Z(.*?)ZE\1B", text)}
        assert expected == found


def test_every_adjacent_pair_of_spaces_leaves_its_neighbors_in_order(renderer):
    spaces = sorted(chr(p) for p in ACCEPTED if ud.category(chr(p)) == "Zs")
    pairs = [first + second for first in spaces for second in spaces]
    history = "\n".join(f"Q{i:03}[A{pair}B]" for i, pair in enumerate(pairs))
    pdf = short_report(history)
    for mode in ("-raw", "-layout"):
        text = extract(pdf, mode)
        found = re.findall(r"Q(\d{3})\[A([^\r\n\f]*?)B\]", text)
        assert [int(index) for index, _ in found] == list(range(len(pairs)))
        assert all(all(ud.category(char) == "Zs" for char in gap) for _, gap in found)


def test_unbroken_value_keeps_its_letters_across_line_and_page_breaks(renderer):
    value = "".join(f"X{i:04}ĦĒᾄﬃZ" for i in range(400))
    pdf = short_report(value)
    for mode in ("-raw", "-layout"):
        pages = extract(pdf, mode).split("\f")
        assert sum(bool(page.strip()) for page in pages) >= 2
        lines = [
            line
            for page in pages
            for line in page.splitlines()
            if "Report S26-000123-R1" not in line and not re.search(r"Page \d+ of \d+", line)
        ]
        history = "\n".join(lines).partition("Clinical history")[2].partition("Signed out")[0]
        assert "".join(history.split()) == value
