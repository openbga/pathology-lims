"""The neighbours of the review's findings (feature/gross, round 1): every page of the grossing
bench that names a demonstration case marks it (G03), and every narrative field and reason says
not to repeat the patient's details (G04)."""

import pytest
from django.urls import reverse

from histology.forms import BlockForm, CorrectionForm, GrossingForm, WithdrawForm
from histology.models import Block
from histology.services import gross_part
from histology.tests.helpers import accession_case

pytestmark = pytest.mark.django_db


@pytest.fixture
def demonstration(accessioner, accession_args, demonstration_patient, assistant, punch, formalin):
    patient = demonstration_patient
    case = accession_case(
        actor=accessioner,
        demonstration=True,
        **accession_args(
            patient=patient,
            parts=[
                {"site_text": "Skin", "procedure": punch, "fixative": formalin},
                {"site_text": "Skin", "procedure": punch, "fixative": formalin},
            ],
        ),
    )
    first, second = case.parts.order_by("sequence")
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=first.pk,
        description="Demonstration description.",
        submission="entire",
        tissue_kept=False,
        blocks=["x"],
    )
    return case, first, second


def test_every_page_naming_a_demonstration_case_marks_it(client, assistant, demonstration):
    case, grossed, waiting = demonstration
    block = Block.objects.get(part=grossed)
    client.force_login(assistant)
    pages = {
        "queue": reverse("histology:queue"),
        "case": reverse("histology:case", args=[case.pk]),
        "gross": reverse("histology:gross", args=[case.pk, waiting.pk]),
        "blocks": reverse("histology:blocks", args=[case.pk, grossed.pk]),
        "correct": reverse("histology:correct", args=[case.pk, grossed.pk]),
        "photographs": reverse("histology:photographs", args=[case.pk, grossed.pk]),
        "withdraw": reverse("histology:withdraw", args=[case.pk, block.pk]),
    }
    unmarked = []
    for name, url in pages.items():
        page = client.get(url)
        assert page.status_code == 200, name
        body = page.content
        assert case.number.encode() in body, name
        if b"(demonstration)" not in body and b"Demonstration record" not in body:
            unmarked.append(name)
    assert not unmarked


def test_a_case_that_is_not_a_demonstration_carries_no_mark(client, assistant, case, grossed):
    client.force_login(assistant)
    block = Block.objects.filter(part__case=case).first()
    page = client.get(reverse("histology:withdraw", args=[case.pk, block.pk])).content
    assert b"Demonstration record" not in page


def test_every_narrative_field_and_reason_says_not_to_repeat_the_patient_details():
    fields = {
        "description": GrossingForm().fields["description"],
        "inking": GrossingForm().fields["inking"],
        "decalcification": GrossingForm().fields["decalcification"],
        "block note": BlockForm().fields["content_note"],
        "correction reason": CorrectionForm().fields["reason"],
        "withdrawal reason": WithdrawForm().fields["reason"],
    }
    silent = [
        name
        for name, field in fields.items()
        if "Do not repeat the patient's name or identifiers" not in str(field.help_text)
    ]
    assert not silent
