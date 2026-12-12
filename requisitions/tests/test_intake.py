"""Intake, permissions, client confirmation, private history and stale forms."""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.utils import timezone

from cases.models import Case, CaseNumberCounter
from cases.services import accession_receipt
from cases.tests.issued import correct_part, move_case
from catalog.services import create_reason, update_reason
from clients.models import ClientContact
from clients.services import update_contact
from core.audit import snapshot
from core.models import AuditEvent
from patients.services import create_patient
from requisitions import selectors, services, starter
from requisitions.models import Contact, Decision, Deficiency, DeficiencyReason, OralRequest
from requisitions.status import holds

from .helpers import contact, decided, deciding, raised, raising


def test_starter_and_supervisor_catalog_keep_history(supervisor, accessioner, case, reason):
    item = raised(accessioner, case, reason)
    update = dict(reason_id=reason.pk, expected_revision=1, name="Leak found", reason="Clearer.")
    with pytest.raises(PermissionDenied):
        create_reason(actor=accessioner, name="New", code="NEW")
    with pytest.raises(PermissionDenied):
        update_reason(actor=accessioner, **update)
    with pytest.raises(ValidationError):
        update_reason(actor=supervisor, **{**update, "reason": " "})
    changed = update_reason(actor=supervisor, **update)
    assert changed.revision == 2
    with pytest.raises(ValidationError):
        update_reason(actor=supervisor, **update)
    with pytest.raises(ValidationError):
        raised(accessioner, case, reason)
    update_reason(
        actor=supervisor,
        reason_id=reason.pk,
        expected_revision=2,
        is_active=False,
        reason="No longer offered.",
    )
    with pytest.raises(ValidationError):
        raised(accessioner, case, changed)
    assert not selectors.offered_reasons(accessioner).exists()
    assert starter.pending()
    starter.load_for_setup(actor=supervisor, reason="Installation.")
    assert not starter.pending()
    assert DeficiencyReason.objects.count() == len(starter.REASONS)
    assert not DeficiencyReason.objects.get(pk=reason.pk).is_active
    item.refresh_from_db()
    assert item.reason_name == "Leaking container"
    assert item.reason_revision == 1
    assert AuditEvent.objects.filter(action="deficiencyreason.updated").count() == 2


def test_at_accession_one_transaction_one_receipt(
    accessioner, accession_args, received, reason, monkeypatch
):
    request_time = received - timedelta(days=2)
    intake = {
        "reason_id": reason.pk,
        "reason_revision": 1,
        "note": "At receipt.",
        "holding": True,
        "specimen_failure": True,
        "part_sequence": 1,
    }
    data = accession_args(submission_id=uuid4(), deficiency=intake, oral_requested_at=request_time)
    with pytest.raises(ValidationError):
        accession_receipt(
            actor=accessioner, **{**data, "deficiency": {**intake, "part_sequence": 2}}
        )
    with monkeypatch.context() as mp:

        def fail(**kwargs):
            raise RuntimeError("Audit could not be recorded.")

        mp.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError):
            accession_receipt(actor=accessioner, **data)
    assert not Case.objects.exists() and not CaseNumberCounter.objects.exists()
    assert not AuditEvent.objects.filter(action="case.accessioned").exists()
    receipt, created = accession_receipt(actor=accessioner, **data)
    assert created
    assert accession_receipt(actor=accessioner, **data) == (receipt, False)
    issue = Deficiency.objects.get()
    assert issue.case_id == receipt.pk and issue.part.designator == "A"
    assert OralRequest.objects.get().requested_at == request_time
    assert AuditEvent.objects.filter(action="oral_request.recorded").count() == 1
    event = AuditEvent.objects.get(action="deficiency.raised")
    assert event.actor == accessioner and event.after["note"] == "At receipt."


def test_roles_parts_and_signed_evidence(
    case, another_case, accessioner, supervisor, billing, reason, make_user, clinic
):
    args = raising(accessioner, case, reason)
    for other in (billing, make_user("portal-intake", client=clinic)):
        with pytest.raises(PermissionDenied):
            services.raise_deficiency(**{**args, "actor": other})
        for read in (
            selectors.open_deficiencies,
            selectors.held_cases,
            selectors.oral_requests,
            selectors.offered_reasons,
        ):
            with pytest.raises(PermissionDenied):
                read(other)
        for read in (
            selectors.case_oral_request,
            selectors.case_deficiencies,
            selectors.available_contacts,
        ):
            with pytest.raises(PermissionDenied):
                read(other, case.pk)
    for changes in (
        {"actor": supervisor},
        {"case_id": another_case.pk},
        {"shown": "changed"},
        {"part_id": another_case.parts.get().pk},
        {"holding": False, "specimen_failure": True},
        {"holding": "no"},
        {"note": " "},
        {"reason_revision": True},
    ):
        with pytest.raises(ValidationError):
            services.raise_deficiency(**{**args, **changes})
    assert not Deficiency.objects.exists()
    issue = services.raise_deficiency(**args)
    with pytest.raises(ValidationError):
        services.raise_deficiency(**args)
    decision = deciding(accessioner, issue)
    with pytest.raises(PermissionDenied):
        services.decide(**{**decision, "actor": billing})
    for changes in ({"note": " "}, {"outcome": "unknown"}, {"cancel": True}, {"condition": "leak"}):
        with pytest.raises(ValidationError):
            services.decide(**{**decision, **changes})
    services.decide(**decision)
    with pytest.raises(ValidationError):
        services.decide(**decision)
    with pytest.raises(ValidationError):
        contact(accessioner, issue)
    assert Decision.objects.count() == 1


def test_confirmation_scope_and_private_history(
    case, parts, accessioner, supervisor, reason, participant, other_clinic, clinic, clinic_site
):
    issue = raised(accessioner, case, reason, parts[0], specimen_failure=True)
    other = raised(accessioner, case, reason, parts[1])
    foreign = ClientContact.objects.create(
        client=other_clinic, name="Other invented contact", phone="555"
    )
    limited = ClientContact.objects.create(client=clinic, name="Site contact", phone="555")
    limited.sites.add(clinic_site)
    assert list(selectors.available_contacts(accessioner, case.pk)) == [participant]
    for person in (foreign, limited):
        with pytest.raises(ValidationError):
            contact(accessioner, issue, person, result="confirmed")
    with pytest.raises(ValidationError):
        contact(accessioner, issue, participant, occurred_at=issue.raised_at - timedelta(seconds=1))
    with pytest.raises(ValidationError):
        contact(accessioner, issue, participant, occurred_at=timezone.now() + timedelta(hours=1))
    attempt = contact(accessioner, issue)
    conversation = contact(accessioner, issue, participant)
    different = contact(accessioner, other, participant, result="confirmed")
    for evidence in (attempt, conversation, different):
        with pytest.raises(ValidationError):
            decided(accessioner, issue, "relabel", confirmation_id=evidence.pk)
    old = deciding(accessioner, issue)
    confirmation = contact(
        accessioner, issue, participant, result="confirmed", staff_id=supervisor.pk
    )
    with pytest.raises(ValidationError, match="out of date"):
        services.decide(**old)
    with pytest.raises(ValidationError):
        decided(accessioner, issue, "relabel", confirmation_id=confirmation.pk, disposition="")
    made = decided(accessioner, issue, "relabel", confirmation_id=confirmation.pk)
    assert made.confirmation_id == confirmation.pk
    assert case.parts.get(pk=parts[0].pk).container_label == parts[0].container_label
    events = list(
        AuditEvent.objects.filter(action="requisition.contact").values_list("after", flat=True)
    )
    assert "client_name" not in snapshot(confirmation) and "staff_name" not in snapshot(
        confirmation
    )
    assert len(events) == 4 and participant.name not in str(events)
    assert any(
        row["staff"] == supervisor.pk and row["recorded_by"] == accessioner.pk for row in events
    )
    update_contact(
        actor=supervisor,
        contact_id=participant.pk,
        expected_revision=1,
        reason="Corrected directory.",
        name="Changed directory name",
    )
    history = selectors.case_deficiencies(supervisor, case.pk)
    assert history[0]["decision"]["parts"] == ["A"]
    assert history[0]["contacts"][-1]["client_name"] == participant.name
    assert history[0]["contacts"][-1]["staff_name"] == supervisor.username
    assert history[0]["contacts"][-1]["recorded_by"] == accessioner.username
    with pytest.raises(ValidationError):
        decided(accessioner, other, "relabel", confirmation_id=different.pk)


def test_confirmation_does_not_survive_a_part_correction_or_patient_move(
    case, parts, supervisor, accessioner, reason, participant, female
):
    issue = raised(accessioner, case, reason, parts[0])
    confirmation = contact(accessioner, issue, participant, result="confirmed")
    stale = deciding(accessioner, issue)
    correct_part(
        actor=supervisor,
        case_id=case.pk,
        part_id=parts[0].pk,
        site_text="Synthetic corrected source",
        reason="Transcription.",
    )
    with pytest.raises(ValidationError, match="out of date"):
        services.decide(**stale)
    with pytest.raises(ValidationError):
        decided(accessioner, issue, "relabel", confirmation_id=confirmation.pk)
    fresh = contact(accessioner, issue, participant, result="confirmed")
    new_patient = create_patient(actor=supervisor, sex=female, family_name="Example-Synthetic")
    move_case(actor=supervisor, case_id=case.pk, to_patient=new_patient.pk, reason="Wrong record.")
    assert holds(case.pk).get() == issue
    with pytest.raises(ValidationError):
        decided(accessioner, issue, "relabel", confirmation_id=fresh.pk)


def test_history_guards_apply_to_direct_writes(
    case, another_case, accessioner, reason, participant
):
    issue = raised(accessioner, case, reason)
    row = contact(accessioner, issue, participant)
    decision = decided(accessioner, issue)
    for item in (issue, row, decision):
        rows = type(item).objects.filter(pk=item.pk)
        with pytest.raises(DatabaseError), transaction.atomic():
            rows.update(id=item.pk)
        with pytest.raises(DatabaseError), transaction.atomic():
            rows._raw_delete(rows.db)
    with pytest.raises(DatabaseError), transaction.atomic():
        DeficiencyReason.objects.filter(pk=reason.pk).update(code="NEW")
    with pytest.raises(DatabaseError), transaction.atomic():
        Deficiency.objects.create(
            case=case,
            part=another_case.parts.get(),
            reason=reason,
            reason_name=reason.name,
            reason_revision=1,
            holding=True,
            specimen_failure=True,
            note="Wrong part.",
            raised_by=accessioner,
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        Contact.objects.create(
            deficiency=issue,
            staff_name="Example",
            staff=accessioner,
            case_revision=case.revision,
            parts_revision=2,
            method="phone",
            result="attempted",
            recorded_by=accessioner,
            occurred_at=timezone.now(),
        )
