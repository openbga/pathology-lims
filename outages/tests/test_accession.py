"""Accessioning a case from a paper receipt: the receiver and the time come from the paper log, one
receipt gives one case, and the receipt is matched in the same transaction."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.urls import reverse

from cases.models import Case
from cases.services import accession_receipt
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import *  # noqa: F403 - the consultation reference rows
from outages import services
from outages.accession import RECEIVER_LEFT
from outages.models import Outcome

pytestmark = pytest.mark.django_db


@pytest.fixture
def accession(accessioner, accession_args):
    def make(receipt, **changes):
        values = accession_args(
            received_by=receipt.received_by_id,
            received_at=receipt.received_at,
            collected_on=receipt.received_at.date(),
            submission_id=uuid.uuid4(),
            paper_receipt=receipt.pk,
        )
        return accession_receipt(actor=accessioner, **{**values, **changes})[0]

    return make


def address(receipt, client=None):
    url = reverse("outages:receipt-accession", args=[receipt.pk])
    return f"{url}?client={client.pk}" if client else url


def posted(response, **changes):
    """What a browser posts from the form as drawn: a disabled control sends nothing."""
    form, formset = response.context["form"], response.context["formset"]
    data = {"part-TOTAL_FORMS": 1, "part-INITIAL_FORMS": 0}
    for field in form:
        value = field.value()
        if field.name == "files" or value in (None, False) or field.field.disabled:
            continue
        data[field.html_name] = value.isoformat() if hasattr(value, "isoformat") else value
    data |= {field.html_name: field.value() for field in formset[0] if field.value() is not None}
    return data | changes


@pytest.mark.parametrize("left", [False, True], ids=["receiver", "receiver-left"])
def test_the_case_takes_its_receipt_from_the_paper(
    left,
    client,
    enter,
    accessioner,
    clinic,
    patient,
    surgical,
    routine,
    punch,
    formalin,
    histotechnologist,
):
    receipt = enter()
    if left:  # the paper still names who took the specimens in
        histotechnologist.groups.clear()
        histotechnologist.is_active = False
        histotechnologist.save(update_fields=["is_active"])
    client.force_login(accessioner)
    assert (
        address(receipt)
        in client.get(reverse("outages:receipt", args=[receipt.pk])).content.decode()
    )
    start = client.get(address(receipt))
    assert "Paper receipt T-001" in start.content.decode()
    drawn = client.get(address(receipt, clinic))
    form = drawn.context["form"]
    assert form["received_by"].value() == histotechnologist.pk
    assert form.fields["received_at"].disabled and form.fields["received_by"].disabled
    data = posted(
        drawn,
        case_type=surgical.pk,
        patient_lookup=patient.number,
        patient=f"{patient.pk}.{patient.revision}",
        collected_on=receipt.received_at.date().isoformat(),
        received_via="courier",
        # Ignored: the paper log decides these.
        received_by=accessioner.pk,
        received_at="2020-01-01T00:00",
        **{
            "part-0-site_text": "Skin, left forearm",
            "part-0-procedure": punch.pk,
            "part-0-fixative": formalin.pk,
        },
    )
    response = client.post(address(receipt, clinic), data)
    assert response.status_code == 302, response.context["form"].errors
    case = Case.objects.get()
    assert response.url == reverse("cases:detail", args=[case.pk])
    assert (case.received_by, case.received_at, case.created_by) == (
        histotechnologist,
        receipt.received_at,
        accessioner,
    )
    receipt.refresh_from_db()
    assert (receipt.outcome, receipt.case) == (Outcome.MATCHED, case)
    assert receipt.changes.last().kind == "accessioned"
    # The same form sent again gives the same case; a new visit goes back to the receipt.
    assert client.post(address(receipt, clinic), data).url == response.url
    assert client.get(address(receipt, clinic)).url == reverse("outages:receipt", args=[receipt.pk])
    assert Case.objects.count() == 1


def test_a_matched_changed_or_closed_receipt_gives_no_case(
    enter, act, accession, accessioner, supervisor, outage
):
    receipt = enter()
    case = accession(receipt)
    for changes, message in (({}, case.number), ({"paper_receipt": 10**9}, "Choose a paper")):
        with pytest.raises(ValidationError) as caught:
            accession(receipt, **changes)
        assert message in caught.value.messages[0]
    other = enter("T-2")
    with pytest.raises(ValidationError, match="changed"):
        accession(other, received_by=supervisor.pk)
    act(services.record_without_case, supervisor, other, on_log=True, reason="Sent back.")
    act(services.close_outage, supervisor, outage, paper_total=2)
    with pytest.raises(ValidationError, match="closed"):
        accession(other)
    assert Case.objects.get() == Case.objects.get(pk=case.pk)


@pytest.mark.django_db(transaction=True)
def test_two_people_at_once_make_one_case(enter, accession):
    receipt = enter()
    ready = Barrier(2)

    def send(_):
        try:
            ready.wait(10)
            return accession(receipt)
        except ValidationError as exc:
            return exc
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, range(2)))
    [refusal] = [item for item in results if isinstance(item, ValidationError)]
    assert Case.objects.get().number in refusal.messages[0]
    receipt.refresh_from_db()
    assert receipt.case == Case.objects.get()


def test_outside_material_needs_a_receiver_who_still_has_a_role(
    enter, accessioner, consultation_args, histotechnologist
):
    receipt = enter()
    args = consultation_args(
        received_by=receipt.received_by_id,
        received_at=receipt.received_at,
        collected_on=receipt.received_at.date(),
        paper_receipt=receipt.pk,
    )
    groups = list(histotechnologist.groups.all())
    histotechnologist.groups.clear()
    with pytest.raises(ValidationError) as caught:
        accession_receipt(actor=accessioner, **args)
    assert caught.value.message_dict == {"received_by": [RECEIVER_LEFT]}
    assert not Case.objects.exists()
    histotechnologist.groups.set(groups)
    case, _ = accession_receipt(actor=accessioner, **args)
    receipt.refresh_from_db()
    assert receipt.case_id == case.pk
