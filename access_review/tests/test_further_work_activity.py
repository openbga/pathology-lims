"""Each step stays with the patient at recording, across both moves and merges."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from access_review.tests.test_merges import entries, event_key
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core import access
from core.models import AccessKind, AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from further_work import selectors, services
from further_work.tests.test_domain import action, placement
from reports.tests.conftest import *  # noqa: F403 - the assigned slide case

pytestmark = pytest.mark.django_db


def test_order_and_event_belong_to_the_patient_at_each_change(
    rf, reader, supervisor, signer, slide_case, patient, other_patient, duplicate
):
    case, slide = slide_case
    order = services.place(**placement(case, slide, signer))
    stale = action(signer, order, "cancel")
    request = rf.get("/")
    request.user = signer
    selectors.note(request, signer, case.pk)
    (note,) = access.noted(request)
    assert note.kind == AccessKind.HISTORY and note.patient_at_read_id == patient.pk
    move(supervisor, case.pk, other_patient)
    access.write(request)
    with pytest.raises(ValidationError):
        services.cancel(**stale, reason="An earlier review.")
    step = services.cancel(**action(signer, order, "cancel"), reason="Change after review.")
    merge(supervisor, duplicate, other_patient)
    replacement = services.place(**placement(case, slide, signer, replaces_id=order.pk))
    expected = {
        patient.pk: {event_key("further_work.ordered", order), ("read", str(note.pk))},
        other_patient.pk: {event_key("further_work.cancelled", step)},
        duplicate.pk: {event_key("further_work.ordered", replacement)},
    }
    keys = set().union(*expected.values())
    for patient_id, wanted in expected.items():
        rows = entries(reader, patient=patient_id)
        assert rows.keys() & keys == wanted
        for key in wanted:
            row = rows[key]
            assert row["case_id"] == case.pk and not row["inferred"]
            assert order.reason not in str(row) and step.reason not in str(row)
    with pytest.raises(PermissionDenied):
        entries(signer, patient=patient.pk)


def test_wrong_actor_or_action_cannot_attribute_an_unrelated_change(
    reader, signer, supervisor, slide_case, patient
):
    case, slide = slide_case
    order = services.place(**placement(case, slide, signer))
    step = services.cancel(**action(signer, order, "cancel"), reason="Wrong request.")
    for obj, operation in ((order, "further_work.ordered"), (step, "further_work.cancelled")):
        forged = {
            (
                "change",
                str(
                    AuditEvent.objects.create(
                        object_type=obj._meta.label_lower,
                        object_id=str(obj.pk),
                        actor=actor,
                        action=action_name,
                        after={},
                    ).pk
                ),
            )
            for actor, action_name in ((supervisor, operation), (signer, "further_work.completed"))
        }
        filtered = entries(reader, patient=patient.pk)
        assert forged.isdisjoint(filtered)
        all_entries = entries(reader, source="change")
        assert all(all_entries[key]["patient"] is None for key in forged)
