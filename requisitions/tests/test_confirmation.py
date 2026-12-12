"""Only a conversation about the current case and parts can authorize relabelling."""

from datetime import timedelta
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from cases.tests.issued import correct_case, correct_part, move_case
from cases.tests.test_corrections import details_of
from core.models import AccessKind, AccessRecord, AuditEvent
from histology.tests.helpers import accession_case
from patients.services import create_patient
from requisitions import selectors, services
from requisitions.models import Contact, Decision, Deficiency, Result

from .helpers import contact, decided, raised
from .test_concurrency import in_order

pytestmark = pytest.mark.django_db


def correction(change, supervisor, case, part, female, clinic_site):
    args = {"actor": supervisor, "case_id": case.pk, "reason": "Corrected at receipt."}
    if change == "part":
        return partial(correct_part, **args, part_id=part.pk, site_text="Corrected source")
    if change == "site":
        return partial(correct_case, **args, **details_of(case, site=clinic_site.pk))
    patient = create_patient(actor=supervisor, sex=female, family_name="Zzotherfamily")
    return partial(move_case, **args, to_patient=patient.pk)


@pytest.mark.parametrize("change", ["move", "part", "site"])
def test_a_late_entry_cannot_confirm_a_corrected_record(
    change, supervisor, accessioner, case, parts, reason, participant, female, clinic_site
):
    issue = raised(accessioner, case, reason, parts[0])
    earlier = timezone.now()
    change_record = correction(change, supervisor, case, parts[0], female, clinic_site)()
    assert issue.raised_at < earlier < change_record.recorded_at
    with pytest.raises(ValidationError, match="changed after this contact"):
        contact(accessioner, issue, participant, result="confirmed", occurred_at=earlier)
    assert not Contact.objects.exists()
    assert not AuditEvent.objects.filter(action="requisition.contact").exists()

    # A direct writer cannot stamp the new revisions onto an old conversation either.
    case.refresh_from_db()
    with pytest.raises(IntegrityError, match="current case and parts"), transaction.atomic():
        Contact.objects.create(
            deficiency=issue,
            staff=accessioner,
            staff_name=accessioner.username,
            client_contact=participant,
            client_name=participant.name,
            contact_revision=participant.revision,
            case_revision=case.revision,
            parts_revision=sum(part.revision for part in case.parts.all()),
            occurred_at=earlier,
            method="phone",
            result=Result.CONFIRMED,
            recorded_by=accessioner,
        )
    previous = contact(accessioner, issue, participant, occurred_at=earlier)
    assert previous.occurred_at == earlier and previous.result == Result.REACHED
    with pytest.raises(ValidationError):
        decided(accessioner, issue, "relabel", confirmation_id=previous.pk)
    assert not Decision.objects.exists()
    current = contact(accessioner, issue, participant, result="confirmed")
    assert (
        decided(accessioner, issue, "relabel", confirmation_id=current.pk).confirmation == current
    )


def test_earlier_confirmation_in_the_same_minute_keeps_actual_seconds(
    client, case, accessioner, reason, participant
):
    start = (timezone.now() - timedelta(minutes=2)).replace(second=8, microsecond=500000)
    issue = Deficiency.objects.create(
        case=case,
        reason=reason,
        reason_name=reason.name,
        reason_revision=reason.revision,
        note="Synthetic issue.",
        holding=True,
        specimen_failure=False,
        raised_by=accessioner,
        raised_at=start,
    )
    client.force_login(accessioner)
    url = reverse("requisitions:contact", args=[case.pk, issue.pk])
    post = {
        "shown": client.get(url).context["form"]["shown"].value(),
        "staff_id": accessioner.pk,
        "client_contact_id": participant.pk,
        "method": "phone",
        "result": "confirmed",
        "when": "earlier",
    }
    before = timezone.localtime(start).strftime("%Y-%m-%dT%H:%M:%S")
    assert client.post(url, {**post, "occurred_at": before}).context["form"].errors["occurred_at"]
    after = start.replace(second=9, microsecond=0)
    post["occurred_at"] = timezone.localtime(after).strftime("%Y-%m-%dT%H:%M:%S")
    assert client.post(url, post).status_code == 302
    saved = Contact.objects.get()
    assert saved.occurred_at == after
    assert decided(accessioner, issue, "relabel", confirmation_id=saved.pk).confirmation == saved


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["move", "part"])
@pytest.mark.parametrize("confirm_first", [True, False])
def test_confirmation_and_correction_take_turns(
    change,
    confirm_first,
    case,
    parts,
    supervisor,
    accessioner,
    reason,
    participant,
    female,
    clinic_site,
):
    issue = raised(accessioner, case, reason, parts[0])
    alter = correction(change, supervisor, case, parts[0], female, clinic_site)
    confirm = partial(
        services.record_contact,
        actor=accessioner,
        case_id=case.pk,
        deficiency_id=issue.pk,
        shown=selectors.evidence(accessioner, case.pk, "contact", issue.pk),
        staff_id=accessioner.pk,
        client_contact_id=participant.pk,
        method="phone",
        result="confirmed",
        occurred_at=None,
    )
    if confirm_first:
        in_order(confirm, alter, refusal=None)
        with pytest.raises(ValidationError, match="client's confirmation"):
            decided(accessioner, issue, "relabel", confirmation_id=Contact.objects.get().pk)
    else:
        assert in_order(alter, confirm).code == "changed"
        assert not Contact.objects.exists()
    assert not Decision.objects.exists()


@pytest.mark.parametrize("change", ["move", "site"])
def test_stale_confirmation_shows_current_case_and_requires_fresh_choices(
    change, client, case, parts, reason, participant, supervisor, accessioner, female, clinic_site
):
    issue = raised(accessioner, case, reason, parts[0])
    client.force_login(accessioner)
    url = reverse("requisitions:contact", args=[case.pk, issue.pk])
    initial = client.get(url)
    previous_number = case.patient.number
    assert previous_number.encode() in initial.content
    post = {
        "shown": initial.context["form"]["shown"].value(),
        "staff_id": accessioner.pk,
        "client_contact_id": participant.pk,
        "method": "phone",
        "result": "confirmed",
        "when": "now",
    }
    correction(change, supervisor, case, parts[0], female, clinic_site)()
    case.refresh_from_db()
    redraw = client.post(url, post)
    assert redraw.status_code == 200 and b"out of date" in redraw.content
    assert "no-store" in redraw["Cache-Control"] and b"data-vr-kept-fields=" not in redraw.content
    for field in (
        case.number,
        case.patient.number,
        case.client.name,
        case.site.name if case.site else "No site recorded",
    ):
        assert field.encode() in redraw.content
    for private in (case.patient.family_name, case.clinical_history, issue.note):
        assert private.encode() not in redraw.content
    if change == "move":
        assert previous_number.encode() not in redraw.content
    assert AccessRecord.objects.filter(
        account=accessioner,
        kind=AccessKind.RECORD,
        object_type="cases.case",
        object_id=str(case.pk),
        patient_at_read_id=case.patient_id,
    ).exists()
    form = redraw.context["form"]
    assert form["shown"].value() != post["shown"]
    for name in ("method", "staff_id", "client_contact_id"):
        assert form[name].value() == str(post[name])
    assert not form["result"].value() and not form["when"].value()
    post["shown"] = form["shown"].value()
    repeated = client.post(url, {**post, "result": "", "when": ""})
    assert repeated.context["form"].errors.keys() == {"when", "result"}
    assert not Contact.objects.exists()
    assert client.post(url, post).status_code == 302
    assert Contact.objects.get().case_revision == case.revision


def test_site_change_removes_an_ineligible_contact_and_preserves_earlier_input(
    client, case, reason, participant, supervisor, accessioner, clinic_site
):
    correct_case(
        actor=supervisor,
        case_id=case.pk,
        reason="Office selected.",
        **details_of(case, site=clinic_site.pk),
    )
    case.refresh_from_db()
    participant.sites.add(clinic_site)
    issue = raised(accessioner, case, reason)
    client.force_login(accessioner)
    url = reverse("requisitions:contact", args=[case.pk, issue.pk])
    shown = client.get(url).context["form"]["shown"].value()
    at = timezone.localtime().strftime("%Y-%m-%dT%H:%M:%S")
    correct_case(
        actor=supervisor,
        case_id=case.pk,
        reason="Organization only.",
        **details_of(case, site=None),
    )
    response = client.post(
        url,
        {
            "shown": shown,
            "staff_id": accessioner.pk,
            "client_contact_id": participant.pk,
            "result": "confirmed",
            "method": "fax",
            "when": "earlier",
            "occurred_at": at,
        },
    )
    assert b"out of date" in response.content and b"No site recorded" in response.content
    assert participant.name.encode() not in response.content
    form = response.context["form"]
    assert form["shown"].value() != shown and "client_contact_id" in form.errors
    assert not form["result"].value() and form["method"].value() == "fax"
    assert form["when"].value() == "earlier" and form["occurred_at"].value() == at
    assert not Contact.objects.exists()


def test_contact_marks_the_demonstration_case_and_patient(
    client, accessioner, accession_args, demonstration_patient, reason
):
    case = accession_case(
        actor=accessioner, **accession_args(patient=demonstration_patient, demonstration=True)
    )
    issue = raised(accessioner, case, reason)
    client.force_login(accessioner)
    response = client.get(reverse("requisitions:contact", args=[case.pk, issue.pk]))
    for number in (case.number, demonstration_patient.number):
        assert f"{number} (demonstration)".encode() in response.content
    assert demonstration_patient.family_name.encode() not in response.content
