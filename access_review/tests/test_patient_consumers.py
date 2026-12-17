"""Patient facts received by access review, including the columns each request reads."""

from contextlib import contextmanager
from datetime import timedelta

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from access_review import services
from access_review.models import Finding, WorkspaceVisit
from cases.tests.test_patient_merges import merge
from core.models import AccessCapacity, AccessKind, AccessRecord
from core.patient_information import fields_of
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from patients.models import Patient, PatientCorrection, PatientIdentifier, PatientMerge
from patients.services import update_patient
from patients.tests.support import FAMILY, GIVEN, IDENTIFIER, MARKED_TEXT, record_patient
from patients.tests.test_patient_data_carriers_are_detected import (
    assert_safe_carrier,
    assert_safe_response,
)

from .test_activity import read
from .test_pages import url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
MODELS = (Patient, PatientCorrection, PatientIdentifier, PatientMerge)
MARKED = frozenset().union(*(fields_of(model) for model in MODELS))


@pytest.fixture
def sample(supervisor, female, mrn):
    return record_patient(supervisor, female, [(mrn, "Example source", IDENTIFIER)])


@contextmanager
def patient_columns():
    """Observe the actual projection, including any deferred loads during rendering."""
    columns = set()

    def observe(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if any(model._meta.db_table in sql for model in MODELS):
            columns.update(column.name for column in context["cursor"].description or ())
        return result

    with connection.execute_wrapper(observe):
        yield columns


def assert_note(response, account, kind, target):
    note = AccessRecord.objects.get(request_ref=response["X-Request-ID"])
    assert note.account_id == account.pk and note.capacity == AccessCapacity.LABORATORY
    assert note.kind == kind and note.emergency_use_id is None
    assert note.object_type == target._meta.label_lower and note.object_id == str(target.pk)
    assert note.patient_at_read_id == (target.pk if isinstance(target, Patient) else None)


def number(patient):
    return {
        "pk": patient.pk,
        "number": patient.number,
        "is_demonstration": patient.is_demonstration,
    }


def test_number_lookup_and_filter_select_one_patient(
    client, reader, viewer_accessioner, supervisor, sample, patient
):
    wanted = read(supervisor, sample)
    read(supervisor, patient)
    lookup = reverse("lookup", args=["review-patient"])
    filters = {"source": "read", "patient": sample.pk}
    client.force_login(viewer_accessioner)
    with patient_columns() as denied:
        assert client.get(lookup, {"q": sample.number}).status_code == 403
        assert client.get(url("workspace"), filters).status_code == 403
    assert not denied and not WorkspaceVisit.objects.exists()

    client.force_login(reader)
    with patient_columns() as columns:
        options = client.get(lookup, {"q": sample.number})
        response = client.get(url("workspace"), filters)
    assert options.status_code == response.status_code == 200
    assert options.json() == {
        "results": [{"value": str(sample.pk), "text": sample.number}],
        "more": False,
    }
    assert_safe_response(options, markers=MARKED_TEXT)
    assert "number" in columns and not columns & MARKED
    facts = response.context["facts"]
    (row,) = facts["rows"]
    assert row["id"] == str(wanted.pk) and row["patient"] == number(sample)
    assert (
        sample.number.encode() in response.content
        and patient.number.encode() not in response.content
    )
    assert_safe_carrier((facts, response.content, dict(response.headers)), markers=MARKED_TEXT)
    visit = WorkspaceVisit.objects.get()
    assert visit.account_id == reader.pk and visit.request_ref == response["X-Request-ID"]
    assert visit.scope == facts["scope"] and visit.scope["patient"] == sample.pk and visit.rows == 1
    assert not AccessRecord.objects.exclude(account=supervisor).exists()


def test_report_keeps_legacy_reads_on_the_original_number(
    client, reader, supervisor, sample, patient
):
    identifier = sample.identifiers.get()
    update_patient(
        actor=supervisor,
        patient_id=sample.pk,
        expected_revision=sample.revision,
        reason="Checked the spelling.",
        family_name="Zzcorrected",
    )
    correction = PatientCorrection.objects.get(patient=sample)
    old = read(supervisor, identifier, occurred_at=timezone.now() - timedelta(minutes=1))
    replaced = read(supervisor, correction)
    merge(supervisor, patient, sample)
    current = read(supervisor, identifier, patient_at_read_id=patient.pk)
    client.force_login(reader)
    for target, related, expected in (
        (sample, patient, [replaced, old]),
        (patient, sample, [current]),
    ):
        with patient_columns() as columns:
            response = client.get(url("patient", target.pk), {"kind": "record"})
        assert response.status_code == 200 and "no-store" in response["Cache-Control"]
        assert "patient_id" in columns and not columns & MARKED
        facts = response.context["facts"]
        assert [row["id"] for row in facts["rows"]] == [str(record.pk) for record in expected]
        assert all(row["patient"] == number(target) for row in facts["rows"])
        assert url("patient", related.pk).encode() in response.content
        assert_safe_carrier(
            (facts, response.content), markers=(*MARKED_TEXT, "Zzcorrected", patient.family_name)
        )
        assert_note(response, reader, AccessKind.ACCESS, target)


@pytest.mark.confirmation
def test_signing_holds_only_the_patients_on_the_transfer(
    client, reader, viewer_accessioner, supervisor, sample, patient, other_patient, monkeypatch
):
    read(supervisor, other_patient)
    identifier = sample.identifiers.get()
    merge(supervisor, patient, sample)
    client.force_login(reader)
    path, data, shown = form_for(
        client,
        url("patient", sample.pk)
        + f"?source=change&record_type={identifier._meta.label_lower}&record={identifier.pk}",
    )
    history = AccessRecord.objects.get(account=reader)
    assert history.kind == AccessKind.HISTORY and history.patient_at_read_id == sample.pk
    assert history.object_type == sample._meta.label_lower and history.object_id == str(sample.pk)
    (transfer,) = [row for row in shown["rows"] if row["previous"]]
    assert transfer["patient"] == number(patient) and transfer["previous"] == number(sample)
    held = []
    share_lock = services.share_lock

    def observe(model, keys):
        locked = share_lock(model, keys)
        if model is Patient:
            held.append(locked)
        return locked

    monkeypatch.setattr(services, "share_lock", observe)
    client.force_login(viewer_accessioner)
    assert client.post(path, data).status_code == 403
    assert not held and not Finding.objects.exists()
    client.force_login(reader)
    with patient_columns() as columns:
        signed = client.post(path, data)
    assert signed.status_code == 302 and held == [sorted((patient.pk, sample.pk))]
    assert not columns & MARKED
    finding = Finding.objects.get()
    detail = client.get(signed["Location"])
    assert detail.status_code == 200 and detail.context["facts"]["rows"] == shown["rows"]
    markers = (*MARKED_TEXT, patient.family_name, other_patient.number)
    assert_safe_response(detail, markers=markers)
    assert_safe_carrier(finding.signature.content, markers=markers)
    assert_note(detail, reader, AccessKind.RECORD, finding)


@pytest.mark.confirmation
def test_reveal_reads_only_the_requested_name(client, reader, viewer, viewer_accessioner, sample):
    path = url("reveal", sample.pk)
    for account in (reader, viewer_accessioner):
        client.force_login(account)
        with patient_columns() as columns:
            refused = client.post(path)
        assert refused.status_code == 403 and not columns
        assert_safe_response(refused, markers=MARKED_TEXT)
    assert not AccessRecord.objects.exists()
    client.force_login(viewer)
    with patient_columns() as columns:
        response = client.post(path)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert columns & MARKED == {"given_names", "family_name"}
    assert response.context["patient"] == number(sample)
    assert response.context["lines"] == [f"{GIVEN} {FAMILY}"]
    assert f"{GIVEN} {FAMILY}".encode() in response.content
    assert_safe_response(response, markers=set(MARKED_TEXT) - {GIVEN, FAMILY})
    assert_note(response, viewer, AccessKind.REVEALED, sample)
