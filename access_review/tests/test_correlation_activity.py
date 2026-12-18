"""Review changes and protected openings retain the patient on each signed case."""

import pytest
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from access_review import activity, selectors
from access_review.models import Finding
from accounts.roles import PATIENT_CAPABILITY, SUPERVISE_CYTOLOGY_CAPABILITY
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core.models import AccessKind, AccessRecord, AuditEvent
from cytology.correlation import record_review
from cytology.correlation_selectors import review
from cytology.models import CorrelationReview
from cytology.tests.conftest import screener as screener
from cytology.tests.correlation_helpers import correlation_cases as correlation_cases
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import he as he
from reports.amendment_forms import selected_category
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import category_for_test
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.gynecology_helpers import supervise

from .test_activity import DEFAULT, read
from .test_cytology_activity_binding import _copies, _key
from .test_merges import entries
from .test_pages import main, url
from .test_signing import form_for

pytestmark = pytest.mark.django_db

REVIEW = "cytology.correlationreview"
CAUSE = "Synthetic discrepancy cause kept with the comparison."
REASON = "Synthetic reason for correcting the comparison."
NOTE = "Synthetic agreement note kept with the comparison."


def record(actor, trigger, peer, **changes):
    return record_review(
        actor=actor,
        trigger_id=trigger.pk,
        peer_id=peer.pk,
        evidence=review(actor, trigger.pk, peer.pk).evidence,
        **({"outcome": "agreement", "cause": NOTE} | changes),
    )


def notes(response, actor):
    found = list(AccessRecord.objects.filter(request_ref=response["X-Request-ID"]))
    assert all(item.account_id == actor.pk and item.emergency_use_id is None for item in found)
    return found


def test_exact_record_and_correction_keep_both_patients_in_one_entry_after_later_merge(
    client, correlation_cases, duplicate, other_patient, patient, reader, signer, supervisor
):
    trigger = correlation_cases.flagged()
    peer = correlation_cases.surgery(patient=duplicate, demonstration=True)
    merge(supervisor, patient, duplicate)
    first = record(signer, trigger, peer)
    correction = record(
        supervise(supervisor),
        trigger,
        peer,
        outcome="minor",
        cause=CAUSE,
        reason=REASON,
        affects_care=False,
    )
    assert correction.previous_id == first.pk
    assert correction.audit_event.after["previous"] == first.pk
    assert first.audit_event.after["previous"] is None
    merge(supervisor, other_patient, patient)
    permission = supervisor.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    supervisor.user_permissions.remove(permission)
    client.force_login(supervisor)
    pair = reverse("cytology:correlation-review", args=[trigger.pk, peer.pk])
    assert client.get(pair).status_code == 403
    with pytest.raises(PermissionDenied):
        selectors.selection(signer, DEFAULT | {"record_type": REVIEW})

    filters = {"source": "change", "record_type": REVIEW}
    all_rows = entries(reader, **filters)
    assert entries(reader, **filters, patient=patient.pk) == all_rows
    assert entries(reader, **filters, patient=duplicate.pk) == all_rows
    assert not entries(reader, **filters, patient=other_patient.pk)
    for saved, actor, label in (
        (first, signer, "Recorded histology correlation"),
        (correction, supervisor, "Corrected histology correlation"),
    ):
        event = saved.audit_event
        assert event.actor_id == actor.pk and event.action == event.object_type == REVIEW
        assert event.object_id == str(saved.pk) and event.reason == "" and not event.before
        assert not {"cause", "reason", "trigger_patient", "peer_patient"} & event.after.keys()
        key = _key(event)
        item = all_rows[key]
        assert entries(reader, **filters, person=actor.pk) == {key: item}
        assert item["action"] == label and item["person"] == actor.username
        assert item["at"] == selectors.instant(event.occurred_at)
        assert item["case_number"] == trigger.report.case.number
        assert item["peer_case_number"] == peer.report.case.number and item["peer_case_demo"]
        assert item["patient"]["pk"] == patient.pk
        assert item["peer_case_patient"]["pk"] == duplicate.pk
        assert item["previous"] is None and not item["inferred"]

    client.force_login(reader)
    address = reverse("access_review:patient", args=[duplicate.pk], query=filters)
    page = client.get(address)
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    assert b"Other case patient" in main(page)
    assert f"Other case {peer.report.case.number} (demonstration)".encode() in main(page)
    assert f'href="{url("patient", patient.pk)}"'.encode() in main(page)
    assert f'href="{url("patient", duplicate.pk)}"'.encode() in main(page)
    form_url, submitted, facts = form_for(client, address)
    assert client.post(form_url, submitted).status_code == 302
    signed = Finding.objects.get()
    assert selectors.signed_facts(reader, signed)["rows"] == facts["rows"]
    evidence = client.get(url("finding", signed.pk))
    assert b"Other case patient" in main(evidence)
    for text in (CAUSE, REASON, NOTE, patient.family_name, duplicate.family_name):
        assert text not in str(all_rows)
        assert text.encode() not in page.content and text.encode() not in evidence.content


def test_only_the_linked_event_gives_a_review_its_patient_and_case(
    correlation_cases, patient, reader, signer, supervisor
):
    trigger = correlation_cases.flagged()
    reviewed = record(signer, trigger, correlation_cases.negative())
    event = reviewed.audit_event
    copied = _copies(event)
    for alterations in (
        {},
        {"after": event.after | {"previous": reviewed.pk}},
        {"actor_id": supervisor.pk},
        {"action": "cytology.correlation_corrected"},
        {"object_id": f"0{reviewed.pk}"},
    ):
        AuditEvent.objects.create(**(copied | alterations))
    fabricated = read(signer, reviewed, patient_at_read_id=patient.pk)
    linked = entries(reader, record_type=REVIEW, patient=patient.pk)
    assert list(linked) == [_key(event)]
    assert linked[_key(event)]["action"] == "Recorded five-year review"
    all_rows = entries(reader, record_type=REVIEW)
    assert len(all_rows) == 7
    assert all_rows["read", str(fabricated.pk)]["patient"] is None
    for key, item in all_rows.items():
        if key != _key(event):
            assert item["case_id"] is None and item["patient"] is None
            assert "peer_case_number" not in item
    scope = DEFAULT | {"record_type": REVIEW, "patient": patient.pk}
    assert (
        activity.count(reader, scope)
        == len(selectors.selection(reader, scope, keys=[f"change:{event.pk}"])["rows"])
        == 1
    )


def test_protected_openings_use_each_cases_historical_patient(
    client, correlation_cases, duplicate, patient, reader, signer, supervisor
):
    trigger = correlation_cases.flagged()
    peer = correlation_cases.surgery(patient=duplicate)
    merge(supervisor, patient, duplicate)
    record(signer, trigger, peer)
    pair = reverse("cytology:correlation-review", args=[trigger.pk, peer.pk])
    client.force_login(signer)
    for response in (client.get(reverse("cytology:correlation")), client.head(pair)):
        assert not notes(response, signer)
    response = client.get(pair)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    opens = notes(response, signer)
    for version, bound_patient in ((trigger, patient), (peer, duplicate)):
        case_id = str(version.report.case_id)
        expected = {
            (AccessKind.RECORD, "cases.case", case_id),
            (AccessKind.HISTORY, "cases.case", case_id),
            (AccessKind.RECORD, "reports.reportversion", str(version.pk)),
        }
        for kind, target, key in expected:
            (note,) = [
                entry
                for entry in opens
                if (entry.kind, entry.object_type, entry.object_id) == (kind, target, key)
            ]
            assert note.patient_at_read_id == bound_patient.pk
            assert ("read", str(note.pk)) in entries(
                reader, patient=bound_patient.pk, source="read"
            )
        for private in (bound_patient.number, bound_patient.family_name):
            assert private.encode() not in response.content
        version_url = reverse("reports:version", args=[version.number])
        assert f'href="{version_url}"'.encode() not in response.content

    signer.user_permissions.add(Permission.objects.get(codename=PATIENT_CAPABILITY))
    response = client.get(pair)
    address = reverse("reports:version", args=[peer.number])
    assert f'href="{address}"'.encode() in response.content
    report = client.get(address)
    assert report.status_code == 200 and "no-store" in report["Cache-Control"]
    (revealed,) = [note for note in notes(report, signer) if note.kind == AccessKind.REVEALED]
    assert revealed.object_id == str(peer.pk) and revealed.patient_at_read_id == duplicate.pk


def test_amendment_handoff_attributes_the_opening_to_the_affected_peer(
    client, correlation_cases, duplicate, patient, reader, signer, supervisor
):
    trigger = correlation_cases.flagged()
    peer = correlation_cases.negative(patient=duplicate)
    merge(supervisor, patient, duplicate)
    category = category_for_test()
    client.force_login(signer)
    action = reverse("cytology:correlation-action", args=[trigger.pk, peer.pk])
    response = client.post(
        action,
        {
            "evidence": review(signer, trigger.pk, peer.pk).evidence,
            "outcome": "minor",
            "cause": CAUSE,
            "affects_care": "yes",
            "category": selected_category(category.pk, category.revision),
            "amendment_reason": "Correct a finding on the synthetic report.",
        },
    )
    assert response.status_code == 302 and response.url == reverse(
        "reports:amend", args=[peer.number]
    )
    saved = CorrelationReview.objects.get()
    assert saved.draft.target_id == peer.pk
    reads = notes(response, signer)
    assert len(reads) == 3
    assert {(item.object_type, item.object_id) for item in reads} == {
        ("cases.case", str(peer.report.case_id)),
        ("reports.reportversion", str(peer.pk)),
        ("reports.amendmentdraft", str(saved.draft_id)),
    }
    assert all(
        item.kind == AccessKind.RECORD and item.patient_at_read_id == duplicate.pk for item in reads
    )
    old = entries(reader, patient=patient.pk, source="read")
    other = entries(reader, patient=duplicate.pk, source="read")
    for item in reads:
        key = "read", str(item.pk)
        assert key in other and key not in old
        assert other[key]["case_number"] == peer.report.case.number
