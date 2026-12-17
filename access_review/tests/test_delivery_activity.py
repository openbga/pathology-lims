"""Review copy changes on the patient for whom the recipient was selected."""

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client as HttpClient

from access_review import activity, selectors
from access_review.models import Finding
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from clients.tests import test_copy_portal
from clients.tests.test_portal_cases import pdf
from core.models import AccessCapacity, AccessKind, AccessRecord, AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from reports import content, delivery
from reports.models import ReportFile, ReportVersion
from reports.tests import test_addendum_staff as staff
from reports.tests.addenda import addendum
from reports.tests.conftest import *  # noqa: F403 - real accession and sign-out fixtures
from reports.tests.conftest import IDENTIFIER_VALUE, sign
from reports.tests.test_delivery import ENDPOINT, REASON, add, recording, withdrawal
from reports.tests.test_delivery import link as link

from .test_merges import SCOPE, entries, event_key
from .test_pages import url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
portal_reader = test_copy_portal.reader


def copy_events(case, recipient):
    return {
        event_key(action, case, after__recipient=recipient.pk)
        for action in ("case.copy_added", "case.copy_withdrawn")
    }


def test_each_selection_and_its_withdrawal_stay_on_the_original_patient(
    reader, supervisor, accessioner, patient, other_patient, duplicate, case, link
):
    initial = add(accessioner, case, link)
    move(supervisor, case.pk, other_patient)
    middle = add(accessioner, case, link)
    merge(supervisor, duplicate, other_patient)
    last = add(accessioner, case, link)
    delivery.withdraw_copy(**withdrawal(accessioner, last))

    groups = [copy_events(case, row) for row in (initial, middle, last)]
    all_copies = set.union(*groups)
    for record, expected in zip((patient, other_patient, duplicate), groups, strict=True):
        shown = entries(reader, patient=record.pk, source="change")
        assert shown.keys() & all_copies == expected
        for key in expected:
            assert shown[key]["case_id"] == case.pk and not shown[key]["inferred"]
            assert shown[key]["patient"]["pk"] == record.pk
            assert shown[key]["previous"] is None
    workspace = entries(reader)
    for value in (patient.family_name, link.clinician.family_name, link.site.name, REASON):
        assert value not in str(workspace)


def test_missing_or_unrelated_recipient_cannot_identify_a_patient(
    reader, supervisor, accessioner, case, another_case, patient, other_patient, link
):
    original = add(accessioner, case, link)
    elsewhere = add(accessioner, another_case, link)
    move(supervisor, case.pk, other_patient)

    def event(details, *, target="cases.case", action="case.copy_withdrawn"):
        row = AuditEvent.objects.create(
            actor=supervisor,
            action=action,
            object_type=target,
            object_id=str(case.pk),
            after=details,
        )
        return "change", str(row.pk)

    unknown = {
        event({}),
        event({"recipient": str(2**63)}),
        event({"recipient": "invalid"}),
        event({"recipient": elsewhere.pk}, action="case.copy_added"),
        event({"recipient": original.pk}, target="catalog.casetype"),
    }
    ordinary = event({"recipient": original.pk}, action="case.synthetic")
    workspace = entries(reader, source="change")
    assert all(workspace[key]["patient"] is None for key in unknown)
    assert workspace[ordinary]["patient"]["pk"] == other_patient.pk
    for record in (patient, other_patient):
        assert not unknown.intersection(entries(reader, patient=record.pk))


@pytest.mark.confirmation
def test_signed_review_retains_copy_events_without_directory_or_recipient_details(
    client, reader, supervisor, accessioner, patient, other_patient, duplicate, case, link
):
    recipient = add(accessioner, case, link)
    move(supervisor, case.pk, other_patient)
    client.force_login(reader)
    page = url("patient", patient.pk) + f"?source=change&record_type=cases.case&record={case.pk}"
    path, data, shown = form_for(client, page)
    index = {(row["source"], row["id"]): row for row in shown["rows"]}
    for key in copy_events(case, recipient):
        assert index[key]["patient"]["pk"] == patient.pk
        assert {"recipient", "withdrawal", "affiliation"}.isdisjoint(index[key])
    assert client.post(path, data).status_code == 302
    merge(supervisor, duplicate, other_patient)
    finding = Finding.objects.get()
    assert selectors.signed_facts(reader, finding)["rows"] == shown["rows"]
    for name in (patient.family_name, link.clinician.family_name, link.client.name, link.site.name):
        assert name not in finding.signature.content


def test_signed_delivery_and_portal_withdrawal_follow_the_issued_version_only(
    supervisor, reader, accessioner, patient, other_patient, drafted, signer, renderer, link
):
    move(supervisor, drafted.pk, other_patient)
    portal = add(accessioner, drafted, link)
    add(accessioner, drafted, link, "print")
    sign(signer, drafted)
    version = ReportVersion.objects.get()
    printed = version.destinations.get(method="print")
    first = delivery.record_delivery(**recording(accessioner, version, printed))
    merge(supervisor, patient, other_patient)
    delivery.withdraw_copy(**withdrawal(accessioner, portal))
    corrected = recording(accessioner, version, printed) | {"endpoint": "Synthetic second desk"}
    delivery.record_delivery(**corrected, reason=REASON, supersedes_id=first.pk)
    keys = copy_events(drafted, portal) | {
        event_key("report.delivery_recorded", version),
        event_key("report.delivery_corrected", version),
    }
    report = entries(reader, patient=other_patient.pk, source="change")
    for key in keys:
        assert report[key]["case_id"] == drafted.pk and not report[key]["inferred"]
        assert report[key]["patient"]["pk"] == other_patient.pk
    assert not keys.intersection(entries(reader, patient=patient.pk))
    for value in (
        ENDPOINT,
        corrected["endpoint"],
        version.content_sha256,
        link.clinician.family_name,
    ):
        assert value not in str(report)


def test_addendum_and_portal_reads_follow_the_signed_patient_after_a_merge(
    client,
    reader,
    supervisor,
    accessioner,
    identified,
    duplicate,
    drafted,
    signer,
    renderer,
    link,
    portal_reader,
):
    selected = add(accessioner, drafted, link)
    first = sign(signer, drafted)
    target = addendum(signer, drafted, first)
    portal = HttpClient()
    portal.force_login(portal_reader)

    def download(version):
        response = portal.get(pdf(version))
        assert response.status_code == 200
        assert response.content == bytes(ReportFile.objects.with_pdf().get(version=version.pk).pdf)
        note = AccessRecord.objects.get(request_ref=response["X-Request-ID"])
        assert note.account_id == portal_reader.pk and note.capacity == AccessCapacity.CLIENT
        assert note.kind == AccessKind.FILE
        assert (note.object_type, note.object_id) == ("reports.reportversion", str(version.pk))
        return "read", str(note.pk)

    keys = {download(first), download(target)}
    assert keys <= entries(reader, patient=identified.pk).keys()
    merge(supervisor, duplicate, identified)
    client.force_login(signer)
    review = staff.preview(client, target.number)
    assert review.status_code == 200
    issued = staff.confirm(client, target.number, staff.claim(review))
    assert issued.status_code == 302
    latest = ReportVersion.objects.get(sequence=3, supplements_id=target.pk)
    for response in (review, issued):
        notes = list(AccessRecord.objects.filter(request_ref=response["X-Request-ID"]))
        assert len(notes) == 3
        assert {(row.object_type, row.object_id) for row in notes} == {
            ("cases.case", str(drafted.pk)),
            ("reports.reportversion", str(first.pk)),
            ("reports.reportversion", str(target.pk)),
        }
        for row in notes:
            assert row.account_id == signer.pk and row.capacity == AccessCapacity.LABORATORY
            assert row.kind == AccessKind.RECORD and row.patient_at_read_id == identified.pk
            keys.add(("read", str(row.pk)))
    keys.update(download(version) for version in (first, target, latest))
    delivery.withdraw_copy(**withdrawal(accessioner, selected))
    for version in (first, target, latest):
        denied = portal.get(pdf(version))
        assert denied.status_code == 404
        assert not AccessRecord.objects.filter(request_ref=denied["X-Request-ID"]).exists()

    keys.update(copy_events(drafted, selected))
    for version in ReportVersion.objects.all():
        action = "report.signed_out" if version.sequence == 1 else "report.addendum_signed"
        keys.add(event_key(action, version))
    shown = entries(reader, patient=identified.pk)
    assert keys.isdisjoint(entries(reader, patient=duplicate.pk))
    for key in keys:
        assert shown[key]["case_id"] == drafted.pk and not shown[key]["inferred"]
        assert shown[key]["patient"]["pk"] == identified.pk
    event = AuditEvent.objects.get(action="report.addendum_signed", object_id=str(latest.pk))
    assert not event.before and not event.reason
    assert event.after == {
        "case": drafted.number,
        "number": latest.number,
        "sequence": 3,
        "kind": "addendum",
        "signoff": latest.signoff_id,
        "signed_at": content.iso_instant(latest.signed_at),
        "supplements": target.pk,
        "destinations": [latest.destinations.get(recipient=selected).pk],
    }
    for value in (
        identified.family_name,
        IDENTIFIER_VALUE,
        staff.RESULTS,
        link.site.name,
        latest.content_sha256,
    ):
        assert value not in str(shown)


def test_patient_permission_and_portal_copy_give_no_review_authority(
    supervisor, accessioner, portal_reader, review_grant, case, patient, link
):
    add(accessioner, case, link)
    portal_reader.user_permissions.add(review_grant)
    scope = SCOPE | {"patient": patient.pk, "source": "change"}
    for denied in (supervisor, portal_reader):
        with pytest.raises(PermissionDenied):
            activity.count(denied, scope)
        with pytest.raises(PermissionDenied):
            selectors.selection(denied, scope)
