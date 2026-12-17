"""A call event follows only its own case, action, actor and patient at entry."""

import pytest
from django.core.exceptions import PermissionDenied

from access_review.tests.test_merges import entries
from cases import corrections
from cases.models import Case
from cases.services import accession_case
from cases.tests.test_correction_services import move
from cases.tests.test_correction_services import other_patient as other_patient
from core.models import AuditEvent
from reports import calls
from reports.tests.test_call_history import (
    DESCRIPTION,
    MESSAGE,
    REASON,
    events,
    raising,
    recording,
    retracting,
    voiding,
)
from reports.tests.test_call_history import recipient as recipient
from signout.services import assign_case

pytestmark = pytest.mark.django_db


def key(event):
    return "change", str(event.pk)


def test_each_call_action_keeps_the_patient_at_entry_even_at_a_move_time(
    reader,
    a_case,
    patient,
    other_patient,
    supervisor,
    accessioner,
    pathologist,
    recipient,
    monkeypatch,
):
    case = Case.objects.get(pk=a_case.pk)
    assign_case(actor=supervisor, case_id=case.pk, seen=None, pathologist=pathologist.pk)
    flag = calls.raise_finding(**raising(pathologist, case))
    call = calls.record_call(**recording(accessioner, case, recipient, flag=flag))
    corrected = calls.record_call(
        **recording(accessioner, case, recipient, prior=call, read_back=True)
    )
    first = {key(event) for event in events()}
    tie = events().get(after__entry=corrected.pk).occurred_at
    with monkeypatch.context() as patch:
        patch.setattr(corrections, "_next_in_history", lambda _case: (tie, 1))
        moved = move(supervisor, case, patient, other_patient)
    assert moved.recorded_at == tie
    calls.void_call(**voiding(supervisor, corrected))
    calls.retract_finding(**retracting(pathologist, flag))
    last = {key(event) for event in events()} - first
    assert len(first) == 3 and len(last) == 2
    move(supervisor, case, other_patient, patient)
    original = entries(reader, patient=patient.pk)
    later = entries(reader, patient=other_patient.pk)
    assert first <= original.keys() and last.isdisjoint(original)
    assert last <= later.keys() and first.isdisjoint(later)
    for event in first | last:
        shown = (original | later)[event]
        assert shown["case_id"] == case.pk and not shown["inferred"]
        for private in (MESSAGE, DESCRIPTION, REASON, recipient.name, patient.family_name):
            assert private not in str(shown)
    with pytest.raises(PermissionDenied):
        entries(pathologist, patient=patient.pk)


def test_bad_call_key_action_actor_or_case_stays_unknown_and_searchable(
    reader, patient, a_case, accessioner, supervisor, recipient, accession_args
):
    case = Case.objects.get(pk=a_case.pk)
    other = accession_case(actor=accessioner, **accession_args())
    call = calls.record_call(**recording(accessioner, case, recipient))
    good = key(events().get())
    base = {
        "actor": accessioner,
        "object_type": "cases.case",
        "object_id": str(case.pk),
        "action": "case.call_recorded",
        "after": {"entry": call.pk},
    }
    unknown = {
        key(AuditEvent.objects.create(**(base | changes)))
        for changes in (
            {"actor": supervisor},
            {"action": "case.call_corrected"},
            {"object_id": str(other.pk)},
            {"after": {}},
            {"after": {"entry": "wrong"}},
            {"after": {"entry": 2**63}},
            {"after": {"entry": None}},
        )
    }
    filtered = entries(reader, patient=patient.pk)
    workspace = entries(reader, source="change")
    assert good in filtered and unknown.isdisjoint(filtered)
    assert all(workspace[event]["patient"] is None for event in unknown)
    assert not any(workspace[event]["inferred"] for event in unknown)
