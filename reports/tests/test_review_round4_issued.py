"""Compare the frozen patient name with a reading of its released PDF. Invented names only.

Review round 4, the reviewer's module adopted: two spellings of one name print alike, composed
(SO20); an accent that does not form one character with a letter is refused, and the spacing
accents the report proves print (SO21)."""

import json
import subprocess
import unicodedata

import pytest
from django.core.exceptions import ValidationError

from core import pdf
from patients.services import update_patient
from reports.models import ReportFile, ReportVersion
from reports.render import render_pdf
from reports.tests.conftest import nothing_signed, poppler_program, sign
from reports.tests.test_render import content

# Two spellings of one name, the accents typed apart in another order; each composes to one
# character (ệ, ǭ, ᾄ), so it prints.
EQUIVALENTS = [
    ("Ane\u0323\u0302la", "Ane\u0302\u0323la"),
    ("Ano\u0328\u0304la", "Ano\u0304\u0328la"),
    ("An\u03b1\u0313\u0301\u0345la", "An\u03b1\u0345\u0313\u0301la"),
]
# The reviewer's spellings: once composed, a letter and an accent are left that have no single
# character, so the sign-out is refused (a letter is one character: core.pdf.ACCEPTED).
LEFT_OVER = [
    ("Anǫ\u0323la", "Anọ\u0328la"),
    ("Anȩ\u0323la", "Anẹ\u0327la"),
    ("Anę\u0323la", "Anẹ\u0328la"),
]


def patient_line(document, mode):
    raw = subprocess.check_output([poppler_program("pdftotext"), mode, "-", "-"], input=document)
    text = raw.decode().partition("Patient")[2].partition("Patient number")[0]
    assert "," in text, text
    return text.strip()


def nfc(text):
    return unicodedata.normalize("NFC", text)


@pytest.mark.parametrize("family,given", EQUIVALENTS)
@pytest.mark.parametrize("mode", ["-raw", "-layout"])
def test_equivalent_spellings_in_the_patient_table_keep_the_letters(renderer, family, given, mode):
    assert family != given and nfc(family) == nfc(given)
    pdf.check_printable([("the patient's name", nfc(family + given))])  # as it is printed
    document = content(family_name=family, given_names=given, text="Synthetic tissue.")
    document["diagnoses"][0]["microscopic"] = ""
    read_family, read_given = patient_line(render_pdf(document), mode).split(",")
    # Exclude spacing as an explanation. A missing base letter cannot pass this comparison.
    assert nfc("".join(read_family.split())) == nfc(family)
    assert nfc("".join(read_given.split())) == nfc(given)


@pytest.mark.django_db
def test_both_patient_names_in_the_stored_pdf_match_the_release(
    renderer, drafted, signer, supervisor
):
    family, given = EQUIVALENTS[0]
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        family_name=family,
        given_names=given,
        reason="Synthetic spelling check.",
    )
    released = sign(signer, drafted)
    frozen = json.loads(ReportVersion.objects.with_content().get(pk=released.pk).content)["patient"]
    assert (frozen["family_name"], frozen["given_names"]) == (family, given)
    issued = bytes(ReportFile.objects.with_pdf().get(version_id=released.pk).pdf)
    observed = patient_line(issued, "-raw").split(",")
    assert [nfc("".join(word.split())) for word in observed] == [nfc(family), nfc(given)]


@pytest.mark.parametrize("family,given", LEFT_OVER)
@pytest.mark.django_db
def test_equivalent_spellings_that_leave_an_accent_over_are_refused(
    drafted, signer, supervisor, family, given
):
    assert nfc(family) == nfc(given)
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        family_name=family,
        given_names=given,
        reason="Synthetic spelling check.",
    )
    with pytest.raises(ValidationError) as refused:
        sign(signer, drafted)
    assert refused.value.code == "unprintable" and "the patient's name" in str(refused.value)
    assert nothing_signed()


@pytest.mark.parametrize(
    "mark",
    ["\u0301", "\u00b4", "`", "q\u0301\u0323"],
    ids=["combining-acute", "spacing-acute", "grave", "two-marks-on-one-letter"],
)
@pytest.mark.django_db
def test_an_accent_entered_on_its_own_is_refused_as_the_sign_out_help_says(
    drafted, signer, supervisor, mark
):
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        given_names=mark,
        reason="Synthetic isolated mark.",
    )
    with pytest.raises(ValidationError) as refused:
        sign(signer, drafted)
    assert refused.value.code == "unprintable" and "the patient's name" in str(refused.value)
    assert nothing_signed()


# The Sign out help: the spacing breve (and the dot above, the ogonek, the Greek accents) are on the
# list and print, on their own too; a letter typed with its accent apart prints composed.
@pytest.mark.parametrize(
    ("given", "printed"),
    [("\u02d8", "\u02d8"), ("e\u0323\u0302", "\u1ec7")],
    ids=["spacing-breve", "decomposed-letter"],
)
@pytest.mark.django_db
def test_a_proven_spacing_accent_and_a_letter_typed_as_its_parts_are_signed(
    renderer, drafted, signer, supervisor, given, printed
):
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        given_names=given,
        reason="Synthetic accent check.",
    )
    released = sign(signer, drafted)
    frozen = json.loads(ReportVersion.objects.with_content().get(pk=released.pk).content)["patient"]
    assert frozen["given_names"] == given
    issued = bytes(ReportFile.objects.with_pdf().get(version_id=released.pk).pdf)
    assert "".join(patient_line(issued, "-raw").split(",")[1].split()) == printed
