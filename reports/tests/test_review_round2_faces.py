"""Neighbours of review round 2's SO01: the report prints from the served faces only, decided from
their character maps before rendering; what is refused is named by its field; the help says which
scripts print and what to do. Synthetic data only."""

import json
import logging
import shutil
import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError

from core import pdf
from patients.services import update_patient
from reports import services
from reports.models import ReportFile
from reports.render import Unprintable, render_pdf
from reports.tests.conftest import nothing_signed, sign
from reports.tests.test_render import content

SERVED = ("Report-Overpass", "Report-DejaVu-Sans")


def embedded_faces(data):
    """The PostScript names of the faces a PDF embeds, without their subset prefix."""
    path = shutil.which("pdffonts")
    if not path:
        pytest.skip("pdffonts is needed to read the faces a PDF embeds")
    lines = subprocess.check_output([path, "-"], input=data).decode().splitlines()[2:]
    return {line.split()[0].split("+", 1)[-1] for line in lines}


def only_served(faces):
    return faces and all(face.startswith(SERVED) for face in faces)


@pytest.mark.parametrize("name", ["Žanéta Ölund", "Νεφάρα", "Журека"])
def test_the_scripts_the_help_names_print_in_the_served_faces(renderer, name):
    source = content(family_name=name)
    issued = render_pdf(source)
    faces = embedded_faces(issued)
    assert only_served(faces), faces


def test_nothing_is_rendered_for_a_refused_value(renderer, monkeypatch):
    from reports import render

    rendered = []
    monkeypatch.setattr(render, "render_document", lambda html, **kw: rendered.append(html))
    with pytest.raises(Unprintable):
        render_pdf(content(family_name="森山"))
    assert rendered == []


def test_a_quiet_log_changes_nothing_about_the_decision(renderer):
    logging.disable(logging.CRITICAL)
    try:
        with pytest.raises(Unprintable) as refused:
            render_pdf(content(family_name="한숲"))
    finally:
        logging.disable(logging.NOTSET)
    assert refused.value.fields == ("the patient's name",)


@pytest.mark.django_db
def test_a_refused_sign_out_says_the_script_is_not_supported_yet(signer, drafted, supervisor):
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        family_name="Invented森",
        reason="Synthetic spelling correction.",
    )
    with pytest.raises(ValidationError) as refused:
        sign(signer, drafted)
    said = " ".join(refused.value.messages)
    assert refused.value.code == "unprintable" and nothing_signed()
    assert "the patient's name" in said and "not supported yet" in said and "森" not in said
    assert services.UNPRINTABLE.split("{")[0] in said


@pytest.mark.django_db
def test_an_issued_report_embeds_only_the_served_faces(signer, drafted, supervisor, renderer):
    update_patient(
        actor=supervisor,
        patient_id=drafted.patient_id,
        expected_revision=drafted.patient.revision,
        family_name="Παπαδοπούλου-Иванова",
        reason="Synthetic spelling correction.",
    )
    sign(signer, drafted)
    data = bytes(ReportFile.objects.with_pdf().get().pdf)
    faces = embedded_faces(data)
    assert only_served(faces) and any(face.startswith("Report-DejaVu-Sans") for face in faces)


def test_the_sign_out_help_names_the_scripts_and_the_way_forward():
    page = json.loads(Path(settings.BASE_DIR, "docs/pages/reports/sign.json").read_text())
    items = [item for section in page["sections"] for item in section["items"]]
    (scripts,) = [item for item in items if item["label"] == "Scripts the report prints"]
    text = scripts["description"]
    for words in ("Latin", "Greek", "Cyrillic", "names the field", "not supported yet"):
        assert words in text


def test_the_faces_cover_what_the_help_says():
    covered = pdf.printable()
    for text in ("ÀÉÎÕÜçñßøœłđ", "ΑΒΓαβγάέή", "АБВабвёЁ", "·°±µ–—“”‘’"):
        assert all(ord(char) in covered for char in text), text
    assert ord("山") not in covered and ord("한") not in covered
