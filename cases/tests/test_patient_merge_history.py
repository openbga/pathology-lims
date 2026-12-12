"""Merging against sign-out, other writers and emergency access on independent connections."""

from datetime import date

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.urls import reverse

from cases.models import Case, CaseCorrection
from cases.selectors import cases_for_patient
from cases.services import accession_case
from cases.status import status_of
from cases.tests import issued
from core.models import AccessRecord, AuditEvent
from emergency import services as emergency
from emergency.models import EmergencyUseEnd, EndCause
from emergency.tests.conftest import *  # noqa: F403 - emergency settings, user and access
from patients import merging
from patients.history import patient_history
from patients.models import Patient, PatientIdentifier, PatientMerge
from patients.selectors import find_patients
from patients.services import add_identifier, create_patient, update_patient
from reports.models import ReportVersion
from reports.selectors import version_content, version_pdf
from reports.tests.conftest import *  # noqa: F403 - accession, histology and sign-out fixtures
from reports.tests.conftest import IDENTIFIER_VALUE, seen_by, sign
from reports.tests.test_concurrency import race

pytestmark = pytest.mark.django_db(transaction=True)
REASON = "Verified both records against the same demonstration requisition."


@pytest.fixture
def destination(supervisor, unknown_sex):
    target = create_patient(
        actor=supervisor, sex=unknown_sex, family_name="Zzexample", birth_date=date(1986, 2, 3)
    )
    return Patient.objects.get(pk=target.pk)


def merge(actor, kept, source, evidence=None):
    return merging.merge_patients(
        actor=actor,
        kept_id=kept.pk,
        merged_id=source.pk,
        evidence=evidence or merging.merge_evidence(actor, kept.pk, source.pk),
        reason=REASON,
    )


def test_signed_case_follows_two_merges_without_changing_its_report_or_collection(
    client,
    renderer,
    drafted,
    signer,
    identified,
    destination,
    supervisor,
    billing,
    female,
    clinic,
    make_user,
    user_with_emergency,
    lab_settings,
    reviewer,
):
    original = identified
    shown = merging.merge_evidence(supervisor, destination.pk, original.pk)
    signed = sign(signer, drafted)
    source_case = Case.objects.values().get(pk=drafted.pk)
    content = version_content(supervisor, signed.number)
    facts, pdf = version_pdf(supervisor, signed.number)
    assert content["patient"]["family_name"] == original.family_name
    assert content["patient"]["identifier"]["value"] == IDENTIFIER_VALUE
    assert status_of(supervisor, drafted) == "signed_out"
    # Signing changed no patient revision. The comparison must nevertheless be redrawn.
    with pytest.raises(ValidationError, match="comparison"):
        merge(supervisor, destination, original, shown)
    assert not PatientMerge.objects.exists()

    use = emergency.start(
        actor=user_with_emergency,
        case_id=drafted.pk,
        reason=lab_settings.reasons[0],
        explanation="Checking a demonstration record.",
        settings_revision=lab_settings.revision,
    )
    result = merge(supervisor, destination, original)
    assert not result.case_numbers and result.linked_case_numbers == (drafted.number,)
    end = EmergencyUseEnd.objects.get(use=use)
    assert end.cause == EndCause.MERGE and use.started_at <= end.ended_at < use.ends_at
    assert AuditEvent.objects.filter(
        actor=supervisor, action=emergency.ENDED, object_id=str(use.pk), after__cause=EndCause.MERGE
    ).exists()
    client.force_login(reviewer)
    page = client.get(reverse("emergency:use", args=[use.pk]))
    assert page.status_code == 200 and page.context["form"] is not None
    assert EndCause.MERGE.label.encode() in page.content
    client.force_login(user_with_emergency)
    assert client.post(reverse("cases:collection-age", args=[drafted.pk])).status_code == 403
    assert not CaseCorrection.objects.filter(case_id=drafted.pk).exists()
    final = create_patient(actor=supervisor, sex=female, family_name="Zzlatest")
    repeated = merge(supervisor, final, destination)
    assert repeated.linked_case_numbers == (drafted.number,)
    update_patient(
        actor=supervisor,
        patient_id=final.pk,
        expected_revision=2,
        reason="Updated spelling.",
        family_name="Zzfinal",
    )

    for patient in (original, destination, final):
        ids = merging.linked_patient_ids(billing, patient.pk)
        assert ids[0] == final.pk and set(ids) == {original.pk, destination.pk, final.pk}
        assert list(cases_for_patient(billing, patient.pk)) == [drafted.pk]
        assert any(
            drafted.number in (entry["detail"] or "")
            for entry in patient_history(billing, patient.pk)
        )
    assert Case.objects.values().get(pk=drafted.pk) == source_case
    assert status_of(supervisor, drafted) == "signed_out"
    assert version_content(supervisor, signed.number) == content
    assert version_pdf(supervisor, signed.number) == (facts, pdf)
    assert [row.pk for row in find_patients(billing, IDENTIFIER_VALUE).patients] == [final.pk]
    with pytest.raises(PermissionDenied):
        version_pdf(billing, signed.number)

    client.force_login(billing)
    page = client.get(reverse("patients:detail", args=[final.pk]))
    assert page.status_code == 200
    assert reverse("cases:detail", args=[drafted.pk]).encode() in page.content
    assert (
        original.number.encode() in page.content
        and original.family_name.encode() not in page.content
    )
    assert b"Signed out" in page.content
    archived = client.get(reverse("patients:detail", args=[original.pk]))
    assert reverse("patients:detail", args=[final.pk]).encode() in archived.content
    client.force_login(supervisor)
    response = client.get(reverse("reports:download", args=[signed.number]))
    assert response.status_code == 200 and response.content == pdf
    assert AccessRecord.objects.filter(
        request_ref=response["X-Request-ID"], kind="file", object_type="reports.reportversion"
    ).exists()
    portal = make_user("no-portal-scope", client=clinic)
    for selector in (merging.linked_patient_ids, cases_for_patient):
        with pytest.raises(PermissionDenied):
            selector(portal, final.pk)


def test_one_of_a_signature_and_merge_can_commit_from_the_same_preview(
    renderer, drafted, signer, identified, destination, supervisor
):
    evidence = merging.merge_evidence(supervisor, destination.pk, identified.pk)
    seen = seen_by(signer, drafted)
    results = race(
        [
            lambda: sign(signer, drafted, seen=seen),
            lambda: merge(supervisor, destination, identified, evidence),
        ]
    )
    assert sorted(result[0] for result in results) == ["ok", "refused"]
    if PatientMerge.objects.exists():
        assert not ReportVersion.objects.exists()
        assert Case.objects.get(pk=drafted.pk).patient_id == destination.pk
        signed = sign(signer, drafted)
        assert (
            version_content(supervisor, signed.number)["patient"]["family_name"]
            == destination.family_name
        )
    else:
        assert ReportVersion.objects.count() == 1
        assert Case.objects.get(pk=drafted.pk).patient_id == identified.pk


def test_opposite_merges_serialize_and_cannot_make_a_cycle(supervisor, patient, destination):
    first = merging.merge_evidence(supervisor, destination.pk, patient.pk)
    other = merging.merge_evidence(supervisor, patient.pk, destination.pk)
    results = race(
        [
            lambda: merge(supervisor, destination, patient, first),
            lambda: merge(supervisor, patient, destination, other),
        ]
    )
    assert sorted(result[0] for result in results) == ["ok", "refused"]
    saved = PatientMerge.objects.get()
    assert merging.linked_patient_ids(supervisor, patient.pk) == (saved.kept_id, saved.merged_id)
    assert Patient.objects.get(pk=saved.kept_id).is_active


def test_merge_and_accession_cannot_leave_an_open_case_on_the_archive(
    supervisor, patient, destination, accessioner, accession_args
):
    token = merging.merge_evidence(supervisor, destination.pk, patient.pk)
    args = accession_args(patient=patient)
    results = race(
        [
            lambda: merge(supervisor, destination, patient, token),
            lambda: accession_case(actor=accessioner, **args),
        ]
    )
    assert sorted(result[0] for result in results) == ["ok", "refused"]
    assert not Case.objects.filter(patient__merged_into__isnull=False).exists()


def test_open_case_move_follows_correction_history_and_ends_only_its_emergency_uses(
    supervisor, patient, destination, accessioner, accession_args, make_use, user_with_emergency
):
    source = accession_case(actor=accessioner, **accession_args())
    own = accession_case(actor=accessioner, **accession_args(patient=destination))
    use = make_use(user_with_emergency, source)
    untouched = make_use(user_with_emergency, own)
    original = Case.objects.get(pk=source.pk)
    merge(supervisor, destination, patient)
    moved = Case.objects.get(pk=source.pk)
    correction = CaseCorrection.objects.get(case=moved)
    end = EmergencyUseEnd.objects.get(use=use)
    assert end.cause == EndCause.CASE and end.ended_at == correction.recorded_at
    assert not EmergencyUseEnd.objects.filter(use=untouched).exists()
    assert moved.sex_label == destination.sex.name and moved.age_value != original.age_value
    assert correction.previous_age_value == original.age_value
    assert correction.transaction_id == correction.merge.transaction_id
    assert correction.recorded_at >= correction.merge.recorded_at
    # The old comparison can no longer be used to cancel the moved case.
    with pytest.raises(ValidationError):
        issued.cancel_case(
            actor=accessioner,
            case_id=source.pk,
            expected_revision=original.revision,
            expected_patient=patient.pk,
            reason=REASON,
        )
    issued.cancel_case(
        actor=accessioner,
        case_id=source.pk,
        expected_revision=moved.revision,
        expected_patient=destination.pk,
        reason=REASON,
    )
    assert list(CaseCorrection.objects.filter(case=moved).values_list("sequence", flat=True)) == [
        1,
        2,
    ]


def test_merge_audit_and_rollback_with_a_redundant_identifier(
    supervisor, patient, destination, mrn, accessioner, accession_args, monkeypatch
):
    from patients import services

    case = accession_case(actor=accessioner, **accession_args())
    unique = "EXAMPLE-ONLY-123"
    repeated = "EXAMPLE-BOTH-456"
    issuer = "Example Test Source"
    add_identifier(
        actor=supervisor, patient_id=patient.pk, scheme=mrn.pk, issuer=issuer, value=unique
    )
    for record in (patient, destination):
        PatientIdentifier.objects.create(patient=record, scheme=mrn, issuer=issuer, value=repeated)
    before = AuditEvent.objects.count()
    token = merging.merge_evidence(supervisor, destination.pk, patient.pk)
    with monkeypatch.context() as patch:
        save = merging.record_event

        def fail(**kwargs):
            if kwargs["action"] == merging.MERGED_HERE:
                raise RuntimeError("Synthetic audit write failure")
            return save(**kwargs)

        patch.setattr(merging, "record_event", fail)
        with pytest.raises(RuntimeError, match="Synthetic"):
            merge(supervisor, destination, patient, token)
    assert AuditEvent.objects.count() == before
    assert Case.objects.get(pk=case.pk).patient_id == patient.pk
    assert not CaseCorrection.objects.exists() and not PatientMerge.objects.exists()
    assert patient.identifiers.filter(is_active=True).count() == 2
    merge(supervisor, destination, patient, token)
    assert [row.pk for row in find_patients(supervisor, repeated).patients] == [destination.pk]
    changes = AuditEvent.objects.filter(reason=REASON)
    assert set(changes.values_list("action", flat=True)) == {
        "case.moved",
        merging.MERGED_HERE,
        merging.MERGED_INTO,
        merging.IDENTIFIER_MERGED,
        merging.IDENTIFIER_RETIRED,
    }
    history = repr(list(changes.values_list("before", "after", "reason")))
    for detail in (
        unique,
        repeated,
        issuer,
        patient.family_name,
        destination.family_name,
        str(patient.birth_date),
        patient.sex.name,
        "age_range",
    ):
        assert detail not in history
    assert any(
        event["title"].startswith("Identifier added")
        for event in patient_history(supervisor, patient.pk)
    )
    with pytest.raises(ValidationError, match="merged"):
        services.update_patient(
            actor=supervisor,
            patient_id=patient.pk,
            expected_revision=2,
            family_name="Zznew",
            reason="Cannot edit a merged source.",
        )


def test_explicit_capability_and_revision_are_rechecked(supervisor, patient, destination, mrn):
    identifier = PatientIdentifier.objects.create(patient=patient, scheme=mrn, value="ID-101")
    token = merging.merge_evidence(supervisor, destination.pk, patient.pk)
    PatientIdentifier.objects.filter(pk=identifier.pk).update(revision=2)
    with pytest.raises(ValidationError, match="comparison"):
        merge(supervisor, destination, patient, token)
    token = merging.merge_evidence(supervisor, destination.pk, patient.pk)
    supervisor.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        merge(supervisor, destination, patient, token)
    assert not PatientMerge.objects.exists()


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_isolation_for_merge_is_read_committed(supervisor, patient, destination, isolation):
    token = merging.merge_evidence(supervisor, destination.pk, patient.pk)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            merge(supervisor, destination, patient, token)


def test_end_for_merge_cannot_be_unapplied_after_an_end(user_with_emergency, a_case, make_use):
    from django.core.management import call_command

    from emergency.access import decision_time

    use = make_use(user_with_emergency, a_case)
    EmergencyUseEnd.objects.create(use=use, ended_at=decision_time(), cause=EndCause.MERGE)
    try:
        with pytest.raises(DatabaseError, match="0004_end_for_merge stays applied"):
            call_command("migrate", "emergency", "0003", interactive=False, verbosity=0)
    finally:
        call_command("migrate", interactive=False, verbosity=0)
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.MERGE


def test_merge_holds_every_other_active_holder_and_identifier_through_the_write(
    supervisor, patient, destination, female, mrn, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor

    from django.db import OperationalError, connections

    other = create_patient(actor=supervisor, sex=female, family_name="Zzanother")
    PatientIdentifier.objects.create(patient=patient, scheme=mrn, value="EXAMPLE-HOLD")
    holder = PatientIdentifier.objects.create(patient_id=other.pk, scheme=mrn, value="EXAMPLE-HOLD")
    original = merging._apply

    def locked(model, pk):
        try:
            with transaction.atomic():
                model.objects.select_for_update(nowait=True).get(pk=pk)
        except OperationalError as exc:
            return exc.__cause__.sqlstate
        finally:
            connections.close_all()
        return None

    def inspect(*args):
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(locked, Patient, other.pk).result(timeout=10) == "55P03"
            assert pool.submit(locked, PatientIdentifier, holder.pk).result(timeout=10) == "55P03"
        return original(*args)

    monkeypatch.setattr(merging, "_apply", inspect)
    result = merging.merge_patients(
        actor=supervisor,
        kept_id=destination.pk,
        merged_id=patient.pk,
        reason=REASON,
        evidence=merging.merge_evidence(supervisor, destination.pk, patient.pk),
        confirm_others=True,
    )
    assert result.identifiers_moved == 1


def test_merge_evidence_expires_during_an_actual_case_lock_wait(
    supervisor, patient, destination, accessioner, accession_args, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue
    from types import SimpleNamespace

    from django.core import signing

    from cases.tests.test_cancellation_and_files_take_turns import (
        backend_pid,
        other_connection,
        wait_for_blocked,
    )

    case = accession_case(actor=accessioner, **accession_args(patient=patient))
    now = int(signing.time.time())
    monkeypatch.setattr(signing, "time", SimpleNamespace(time=lambda: now))
    evidence = merging.merge_evidence(supervisor, destination.pk, patient.pk)
    before = AuditEvent.objects.count()
    worker = Queue()

    def run_merge():
        worker.put(backend_pid())
        return merge(supervisor, destination, patient, evidence)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            Case.objects.select_for_update().get(pk=case.pk)
            job = pool.submit(other_connection, run_merge)
            wait_for_blocked(worker.get(timeout=10))
            now += int(merging.EVIDENCE_MAX_AGE.total_seconds()) + 1
        with pytest.raises(ValidationError, match="expired") as refused:
            job.result(timeout=20)
    assert refused.value.error_list[0].code == "changed"
    assert not PatientMerge.objects.exists()
    assert not CaseCorrection.objects.exists()
    assert Case.objects.get(pk=case.pk).patient_id == patient.pk
    assert AuditEvent.objects.count() == before
    assert merge(supervisor, destination, patient).case_numbers == (case.number,)
