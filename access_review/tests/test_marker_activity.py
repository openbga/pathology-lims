"""Attribute marker audit events using the immutable revision's recorded patient."""

import pytest
from django.core.exceptions import PermissionDenied

from access_review import services
from access_review.models import Finding
from cases import corrections
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from catalog.selectors import current_marker_choice
from core.models import AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from reports.tests.conftest import *  # noqa: F403
from signout import markers
from signout.tests.test_marker_results import checked as checked
from signout.tests.test_marker_results import choice as choice
from signout.tests.test_marker_results import claim
from signout.tests.test_marker_results import marker as marker

from .test_merges import entries
from .test_pages import url
from .test_signing import form_for

pytestmark = pytest.mark.django_db

TYPE = "signout.markerresultrevision"
RESULT = "Synthetic observation withheld from activity."
SECOND = "Synthetic correction withheld from activity."
REASON = "Synthetic reason withheld from activity."
WITHDRAWAL = "Synthetic withdrawal reason withheld from activity."


def _event(revision):
    return AuditEvent.objects.get(object_type=TYPE, object_id=str(revision.pk))


def _key(event):
    return "change", str(event.pk)


def test_entries_follow_the_recorded_patient_across_a_tied_move_and_a_merge(
    reader,
    supervisor,
    signer,
    checked,
    choice,
    marker,
    patient,
    other_patient,
    duplicate,
    monkeypatch,
):
    case, slide = checked
    first = markers.save_result(
        **claim(signer, case, slide),
        choice_revision_id=current_marker_choice(choice).pk,
        narrative=RESULT,
        intensity="+00012.3400",
        intensity_unit="Example intensity units",
    )
    before = _event(first)
    with monkeypatch.context() as patch:
        patch.setattr(corrections, "_next_in_history", lambda _case: (before.occurred_at, 1))
        moved = move(supervisor, case.pk, other_patient)
    assert moved.recorded_at == before.occurred_at
    second = markers.save_result(**claim(signer, case, slide), narrative=SECOND, reason=REASON)
    merge(supervisor, duplicate, other_patient)
    withdrawn = markers.withdraw_result(**claim(signer, case, slide), reason=WITHDRAWAL)

    for owner, event, revision in (
        (patient, before, first),
        (other_patient, _event(second), second),
        (duplicate, _event(withdrawn), withdrawn),
    ):
        filters = {"record_type": TYPE, "source": "change", "person": signer.pk}
        shown = entries(reader, patient=owner.pk, **filters)
        assert shown.keys() == {_key(event)}
        row = shown[_key(event)]
        assert row["case_id"] == case.pk and row["case_number"] == case.number
        assert row["patient"]["number"] == owner.number and not row["inferred"]
        assert entries(reader, record=str(revision.pk), **filters) == shown
        for private in (
            owner.family_name,
            RESULT,
            SECOND,
            REASON,
            WITHDRAWAL,
            marker.code,
            marker.name,
            choice.name,
            first.intensity,
            first.intensity_unit,
            first.output,
        ):
            assert private not in str(row)


def test_unassociated_and_duplicate_audit_events_cannot_take_the_revision_link(
    reader, signer, supervisor, checked, patient
):
    case, slide = checked
    revision = markers.save_result(**claim(signer, case, slide), narrative=RESULT)
    original = _event(revision)
    saved = {
        "object_type": TYPE,
        "object_id": str(revision.pk),
        "actor": signer,
        "action": original.action,
        "after": original.after,
        "occurred_at": original.occurred_at,
    }
    unknown = {
        _key(AuditEvent.objects.create(**(saved | difference)))
        for difference in (
            {"actor": supervisor},
            {"action": "marker.changed"},
            {"object_id": str(2**63)},
            {"after": {"case": case.pk}},
            {"after": original.after | {"narrative": SECOND}},
            {"reason": REASON},
            {},  # Same time and payload, inserted outside the original write's transaction.
        )
    }
    assert entries(reader, patient=patient.pk, record_type=TYPE).keys() == {_key(original)}
    all_rows = entries(reader, source="change", record_type=TYPE)
    assert all_rows.keys() == unknown | {_key(original)}
    assert all(all_rows[k]["case_id"] is None and all_rows[k]["patient"] is None for k in unknown)


def test_marker_activity_requires_review_authority_and_signs_only_safe_facts(
    client, reader, signer, checked, patient
):
    case, slide = checked
    revision = markers.save_result(
        **claim(signer, case, slide),
        narrative=RESULT,
        intensity="+1234.005",
        intensity_unit="Synthetic intensity unit",
    )
    address = url("patient", patient.pk) + f"?source=change&record_type={TYPE}&record={revision.pk}"
    with pytest.raises(PermissionDenied):
        entries(signer, patient=patient.pk, record_type=TYPE)
    client.force_login(signer)
    assert client.get(address).status_code == 403

    client.force_login(reader)
    path, posted, facts = form_for(client, address)
    assert [row["case_number"] for row in facts["rows"]] == [case.number]
    assert client.post(path, posted).status_code == 302
    finding = Finding.objects.get()
    saved = AuditEvent.objects.get(action=services.SIGNED)
    response = client.get(url("finding", finding.pk))
    assert response.status_code == 200
    assert case.number in response.content.decode()
    for private in (RESULT, revision.intensity, revision.intensity_unit, patient.family_name):
        assert private not in str(facts)
        assert private not in finding.signature.content
        assert private not in response.content.decode()
        assert private not in str(saved.after)
