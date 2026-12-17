"""Independent release verification: exact displayed and stored strings, digests and PDF text.

Review round 5, the reviewer's module adopted (SO20, SO21): a letter is one character, so a
letter and an accent left over once composed are refused, naming the field."""

import hashlib
import json
import subprocess
import unicodedata

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core import signoffs
from patients.services import update_patient
from reports.models import ReportFile, ReportVersion
from reports.tests.conftest import nothing_signed, part_ids, poppler_program, sign
from signout.diagnosis import save_diagnosis

pytestmark = pytest.mark.django_db


def nfc(text):
    return unicodedata.normalize("NFC", text)


def read(file, mode):
    text = subprocess.check_output([poppler_program("pdftotext"), mode, "-", "-"], input=file)
    return nfc("".join(text.decode().split()))


def rename(drafted, supervisor, family, given):
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        family_name=family,
        given_names=given,
        reason="Synthetic review spelling.",
    )


def test_frozen_content_web_pages_download_and_signoff_keep_the_original_spelling(
    client, renderer, signer, drafted, supervisor
):
    family, given = "FaE\u0302\u0323", "Gi\u1ec7"
    rename(drafted, supervisor, family, given)
    first_part = part_ids(drafted)[0]
    diagnosis = drafted.diagnoses.order_by("id").first()
    phrase = "ReviewE\u0302\u0323N Ω µμ Ω Å Å"
    save_diagnosis(
        actor=signer,
        case_id=drafted.pk,
        parts=[first_part],
        diagnosis_id=diagnosis.pk,
        expected_revision=diagnosis.revision,
        text=phrase,
    )
    assert phrase != nfc(phrase)
    client.force_login(signer)
    preview = client.get(reverse("reports:sign", args=[drafted.pk]))
    assert preview.status_code == 200
    markup = preview.content.decode()
    assert phrase in markup and nfc(phrase) not in markup
    assert family not in markup

    release = sign(signer, drafted)
    version = ReportVersion.objects.with_content().get(pk=release.pk)
    stored = json.loads(version.content)
    assert stored["patient"]["family_name"] == family and stored["patient"]["given_names"] == given
    assert phrase in [entry["diagnosis"] for entry in stored["diagnoses"]]
    content_hash = hashlib.sha256(version.content.encode()).hexdigest()
    assert content_hash == version.content_sha256
    assert hashlib.sha256(nfc(version.content).encode()).hexdigest() != content_hash
    row = ReportFile.objects.with_pdf().get(version_id=version.pk)
    data = bytes(row.pdf)
    file_hash = hashlib.sha256(data).hexdigest()
    assert row.size == len(data) and row.pdf_sha256 == file_hash
    assert signoffs.intact(version.signoff)
    record = json.loads(version.signoff.content)["record"]
    assert (record["content_sha256"], record["pdf_sha256"]) == (content_hash, file_hash)
    for mode in ("-raw", "-layout"):
        actual = read(data, mode)
        assert nfc(family + "," + given) in actual
        assert nfc("".join(phrase.split())) in actual
    client.force_login(supervisor)
    page = client.get(reverse("reports:version", args=[version.number]))
    assert page.status_code == 200
    markup = page.content.decode()
    assert family in markup and phrase in markup and nfc(phrase) not in markup
    reply = client.get(reverse("reports:download", args=[version.number]))
    assert reply.status_code == 200
    assert reply.content == data


@pytest.mark.parametrize(
    "given",
    [
        "\u0301A",
        "2\u0301",
        "A \u0301",
        "A.\u0301",
        "q\u0323\u0301",
        "\u0301\u1ec7\u0304",
        "q\u0301\u0302\u0303",
        "\u1100\u1161\u11a8",
        "\u304b\u3099",
        "q\u036f",
        "p\u0307",
    ],
    ids=[
        "leading",
        "digit",
        "space",
        "punctuation",
        "two-left",
        "before-and-after",
        "three-left",
        "hangul-jamo",
        "kana",
        "unlisted-mark",
        "accepted-parts-compose-off-list",
    ],
)
def test_refused_source_names_the_field_and_persists_nothing(signer, supervisor, drafted, given):
    rename(drafted, supervisor, "Example", given)
    with pytest.raises(ValidationError) as refusal:
        sign(signer, drafted)
    assert refusal.value.code == "unprintable"
    message = " ".join(refusal.value.messages)
    assert "the patient's name" in message and given not in message
    assert nothing_signed()


@pytest.mark.parametrize(
    "first,second",
    [
        ("AnӐ\u0323la", "AnӖ\u0323la"),
        ("AnἨ\u0323la", "AnἈ\u0323la"),
        ("Anẻ\u0331la", "Anẽ\u0331la"),
        ("AnЁla", "AnЁ\u0323la"),
    ],
    ids=["cyrillic", "greek", "latin", "plain-and-marked"],
)
def test_distinct_names_with_an_accent_left_over_are_refused_and_nothing_is_written(
    signer, supervisor, drafted, first, second
):
    assert first != second and (first, second) == (nfc(first), nfc(second))
    rename(drafted, supervisor, first, second)
    with pytest.raises(ValidationError) as refusal:
        sign(signer, drafted)
    assert refusal.value.code == "unprintable"
    assert "the patient's name" in " ".join(refusal.value.messages)
    assert nothing_signed()


@pytest.mark.parametrize(
    "first,second",
    [("AnӐla", "AnӖla"), ("AnἨla", "AnἈla"), ("Anẻla", "Anẽla"), ("Anϳla", "Anјla")],
    ids=["cyrillic", "greek", "latin", "greek-yot-cyrillic-je"],
)
def test_distinct_accepted_patient_names_stay_distinct_in_the_issued_pdf(
    renderer, signer, supervisor, drafted, first, second
):
    assert first != second and (first, second) == (nfc(first), nfc(second))
    rename(drafted, supervisor, first, second)
    issued = sign(signer, drafted)
    version = ReportVersion.objects.with_content().get(pk=issued.pk)
    original = json.loads(version.content)["patient"]
    assert (original["family_name"], original["given_names"]) == (first, second)
    file = bytes(ReportFile.objects.with_pdf().get(version_id=issued.pk).pdf)
    pair = first + "," + second
    observed = {
        mode: read(file, mode).split("Patient", 1)[1].split("Patientnumber", 1)[0]
        for mode in ("-raw", "-layout")
    }
    assert set(observed.values()) == {pair}, observed
