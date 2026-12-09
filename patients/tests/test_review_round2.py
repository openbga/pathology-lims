"""Review round 2 of Patients and their identifiers (.local fix-verification report: R10, R25,
V1 to V4): each open point at its cause, with the cases next to it. R01, R05 and R18 are walked
structurally in test_patients_surface.py; V5 in tests/test_security_settings.py."""

from datetime import date

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models.signals import pre_save
from django.urls import reverse

from accounts.setup import setup_lab
from catalog.services import update_sex_value
from clients.clinicians import update_scheme
from clients.models import IdentifierScheme
from core.models import AccessKind, AccessRecord, AuditEvent
from patients import services
from patients.history import patient_history
from patients.models import Patient, PatientCorrection, PatientIdentifier

from .conftest import PASSWORD
from .support import FAMILY, IDENTIFIER, PHONE, record_patient
from .test_database import Worker, waiting

pytestmark = pytest.mark.django_db


# --- V1: a confirmed save holds the holders' revisions it signs ---------------------------------


def holder_locked(pk):
    """Whether another connection is kept from changing patient `pk` (NOWAIT)."""

    def probe():
        try:
            with transaction.atomic():
                Patient.objects.select_for_update(no_key=True, nowait=True).values_list(
                    "pk", flat=True
                ).get(pk=pk)
        except OperationalError as exc:
            if getattr(exc.__cause__, "sqlstate", None) == "55P03":
                return True
            raise
        return False

    return Worker(probe).start().join()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "path", ["add", "create", "reactivate-identifier", "reactivate-patient", "correct"]
)
def test_every_confirmed_save_holds_its_holders_until_it_is_saved(keeper, female, mrn, path):
    """The reviewer's control check, on each path that confirms a duplicate."""
    first = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    second = record_patient(keeper, female, family_name="Example-Second")
    if path == "add":
        call = lambda **c: services.add_identifier(  # noqa: E731
            actor=keeper, patient_id=second.pk, scheme=mrn, issuer="Example", value=IDENTIFIER, **c
        )
    elif path == "create":
        call = lambda **c: services.create_patient(  # noqa: E731
            actor=keeper,
            sex=female,
            family_name="Zzthird",
            identifiers=[(mrn, "", IDENTIFIER)],
            **c,
        )
    elif path == "reactivate-identifier":
        own = PatientIdentifier.objects.create(
            patient=second, scheme=mrn, issuer="Example", value=IDENTIFIER, is_active=False
        )
        call = lambda **c: services.set_identifier_status(  # noqa: E731
            actor=keeper, identifier_id=own.pk, expected_revision=1, is_active=True, reason="X", **c
        )
    elif path == "correct":
        own = PatientIdentifier.objects.create(
            patient=second, scheme=mrn, issuer="Example", value="DEMO-WRONG"
        )
        call = lambda **c: services.correct_identifier(  # noqa: E731
            actor=keeper,
            identifier_id=own.pk,
            expected_revision=1,
            value=IDENTIFIER,
            issuer="Example",
            reason="X",
            **c,
        )
    else:
        PatientIdentifier.objects.create(
            patient=second, scheme=mrn, issuer="Other", value=IDENTIFIER, is_active=True
        )
        Patient.objects.filter(pk=second.pk).update(is_active=False)
        call = lambda **c: services.set_patient_status(  # noqa: E731
            actor=keeper, patient_id=second.pk, expected_revision=1, is_active=True, reason="X", **c
        )
    with pytest.raises(services.DuplicateIdentifier) as notice:
        call()
    observed = []

    def observe(sender, instance, **kwargs):
        observed.append(holder_locked(first.pk))

    for model in (PatientIdentifier, Patient):
        pre_save.connect(observe, sender=model, weak=False)
    try:
        call(confirm_duplicates=True, confirmation=notice.value.confirmation)
    finally:
        for model in (PatientIdentifier, Patient):
            pre_save.disconnect(observe, sender=model)
    assert observed and all(observed), "a holder was free to change before the confirmed save"


@pytest.mark.django_db(transaction=True)
def test_a_holder_corrected_during_a_confirmation_waits_and_then_is_seen(keeper, female, mrn):
    """A correction of a holder that starts while a confirmed save is under way waits for it, so
    the save is made against the revision it signed."""
    first = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    second = record_patient(keeper, female, family_name="Example-Second")
    with pytest.raises(services.DuplicateIdentifier) as notice:
        services.add_identifier(actor=keeper, patient_id=second.pk, scheme=mrn, value=IDENTIFIER)
    with transaction.atomic():
        services.add_identifier(
            actor=keeper,
            patient_id=second.pk,
            scheme=mrn,
            value=IDENTIFIER,
            confirm_duplicates=True,
            confirmation=notice.value.confirmation,
        )
        worker = Worker(
            lambda: services.update_patient(
                actor=keeper, patient_id=first.pk, expected_revision=1, reason="X", phone=""
            )
        ).start()
        assert waiting(worker, seconds=0.5)
    assert worker.join().revision == 2


# --- V2 and R10: one comparison of an identifier's identity, and its correction -----------------


@pytest.mark.parametrize(
    "first,second",
    [
        ("Example Straße", "Example STRASSE"),
        ("Example Hospital", "EXAMPLE HOSPITAL"),
        ("St. Example's", "St Examples"),
        ("Ｅｘａｍｐｌｅ", "Example"),  # full-width letters
    ],
)
def test_entering_two_issuers_together_and_separately_gives_one_decision(
    keeper, female, mrn, first, second
):
    def together():
        services.create_patient(
            actor=keeper,
            sex=female,
            identifiers=[(mrn, first, "DEMO-BATCH"), (mrn, second, "DEMO-BATCH")],
        )

    def separately():
        patient = services.create_patient(
            actor=keeper, sex=female, identifiers=[(mrn, first, "DEMO-SINGLE")]
        )
        services.add_identifier(
            actor=keeper, patient_id=patient.pk, scheme=mrn, issuer=second, value="DEMO-SINGLE"
        )

    def database():
        patient = record_patient(keeper, female, [(mrn, first, "DEMO-DB")])
        PatientIdentifier.objects.create(
            patient=patient, scheme=mrn, issuer=second, value="DEMO-DB"
        )

    decisions = []
    for operation in (together, separately, database):
        try:
            with transaction.atomic():
                operation()
            decisions.append("accepted")
        except ValidationError, IntegrityError:
            decisions.append("refused")
    assert decisions == ["refused"] * 3


def test_another_issuer_is_another_identifier_on_every_path(keeper, female, mrn):
    patient = services.create_patient(
        actor=keeper,
        sex=female,
        identifiers=[(mrn, "Issuer A", "DEMO-1"), (mrn, "Issuer B", "DEMO-1")],
    )
    services.add_identifier(
        actor=keeper, patient_id=patient.pk, scheme=mrn, issuer="Issuer C", value="demo 1"
    )
    assert PatientIdentifier.objects.filter(patient_id=patient.pk, is_active=True).count() == 3


@pytest.mark.parametrize(
    "replacement,issuer",
    [
        ("DEMO 42", "Example"),  # spacing of the value only
        ("demo-42", "Example"),  # letter case of the value only
        ("DEMO-42", "EXAMPLE"),  # letter case of the issuer only
        ("DEMO-43", "Example"),  # another value
        ("DEMO-42", "Example B"),  # another issuer
    ],
)
def test_a_sole_identifier_is_corrected_whatever_was_written_wrongly(
    keeper, female, mrn, replacement, issuer
):
    patient = services.create_patient(
        actor=keeper, sex=female, identifiers=[(mrn, "Example", "DEMO-42")]
    )
    old = PatientIdentifier.objects.get(patient_id=patient.pk)
    with pytest.raises(ValidationError, match="the one that names them"):
        services.set_identifier_status(
            actor=keeper, identifier_id=old.pk, expected_revision=1, is_active=False, reason="X"
        )
    result = services.correct_identifier(
        actor=keeper,
        identifier_id=old.pk,
        expected_revision=1,
        value=replacement,
        issuer=issuer,
        reason="Correct transcription",
    )
    active = PatientIdentifier.objects.get(patient_id=patient.pk, is_active=True)
    assert (active.pk, active.value, active.issuer) == (result.pk, replacement, issuer)
    old.refresh_from_db()
    assert not old.is_active and old.value == "DEMO-42" and old.revision == 2
    corrected = AuditEvent.objects.get(action="patient_identifier.corrected")
    assert (
        corrected.reason == "Correct transcription" and corrected.after["replaced_by"] == active.pk
    )
    added = AuditEvent.objects.filter(action="patient_identifier.added").latest("occurred_at")
    assert added.after["corrects"] == old.pk
    assert "DEMO" not in str([corrected.before, corrected.after, added.after])


def test_a_correction_refuses_what_it_should(keeper, keeper_without_grant, female, mrn, health):
    patient = record_patient(keeper, female, [(mrn, "Example", "DEMO-77"), (health, "", "DEMO-88")])
    first, second = PatientIdentifier.objects.filter(patient=patient).order_by("pk")

    def correct(identifier, actor=keeper, revision=1, value="DEMO 77", issuer="Example"):
        return services.correct_identifier(
            actor=actor,
            identifier_id=identifier.pk,
            expected_revision=revision,
            value=value,
            issuer=issuer,
            reason="Fix",
        )

    with pytest.raises(PermissionDenied):
        correct(first, actor=keeper_without_grant)
    with pytest.raises(ValidationError, match="changed"):
        correct(first, revision=9)
    with pytest.raises(ValidationError, match="Change at least one"):
        correct(first, value="DEMO-77")
    # Into an identifier the patient already holds under the same scheme: refused.
    services.add_identifier(actor=keeper, patient_id=patient.pk, scheme=mrn, value="DEMO-99")
    with pytest.raises(ValidationError, match="from this issuer"):
        correct(first, value="demo 99", issuer="")
    # An inactive identifier is reactivated or replaced, not corrected.
    services.set_identifier_status(
        actor=keeper, identifier_id=second.pk, expected_revision=1, is_active=False, reason="X"
    )
    with pytest.raises(ValidationError, match="Only an active identifier"):
        correct(second, revision=2, value="DEMO 88", issuer="")
    # Nothing refused left a change behind.
    assert PatientIdentifier.objects.filter(patient=patient, is_active=True).count() == 2
    assert not AuditEvent.objects.filter(action="patient_identifier.corrected").exists()


def test_a_correction_to_another_patients_identifier_asks_to_confirm(keeper, female, mrn):
    record_patient(keeper, female, [(mrn, "", "DEMO-HELD")])
    patient = record_patient(keeper, female, [(mrn, "", "DEMO-MINE")], family_name="Zzmine")
    mine = PatientIdentifier.objects.get(patient=patient)
    with pytest.raises(services.DuplicateIdentifier) as notice:
        services.correct_identifier(
            actor=keeper,
            identifier_id=mine.pk,
            expected_revision=1,
            value="DEMO HELD",
            issuer="",
            reason="Typed the wrong record",
        )
    assert PatientIdentifier.objects.get(pk=mine.pk).is_active  # nothing saved
    services.correct_identifier(
        actor=keeper,
        identifier_id=mine.pk,
        expected_revision=1,
        value="DEMO HELD",
        issuer="",
        reason="Typed the wrong record",
        confirm_duplicates=True,
        confirmation=notice.value.confirmation,
    )
    added = AuditEvent.objects.filter(action="patient_identifier.added").latest("occurred_at")
    assert added.after["confirmed_duplicate_of"]


def test_a_retired_scheme_refuses_a_correction(keeper, supervisor, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "", "DEMO-RET")])
    identifier = PatientIdentifier.objects.get(patient=patient)
    update_scheme(
        actor=supervisor,
        scheme_id=mrn.pk,
        expected_revision=mrn.revision,
        reason="No longer used",
        is_active=False,
    )
    with pytest.raises(ValidationError, match="retired"):
        services.correct_identifier(
            actor=keeper,
            identifier_id=identifier.pk,
            expected_revision=1,
            value="DEMO RET",
            issuer="",
            reason="Spacing",
        )


def test_the_correct_identifier_page(client, keeper, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "Example", IDENTIFIER)])
    identifier = PatientIdentifier.objects.get(patient=patient)
    url = reverse("patients:identifier-correct", args=[identifier.pk])
    client.force_login(keeper)
    page = client.get(url)
    content = page.content.decode()
    assert page.status_code == 200 and identifier.masked in content
    assert IDENTIFIER not in content and 'value="Example"' in content
    assert (
        AccessRecord.objects.filter(
            account=keeper, kind=AccessKind.RECORD, object_type="patients.patientidentifier"
        ).count()
        == 1
    )
    detail = client.get(reverse("patients:detail", args=[patient.pk])).content.decode()
    assert url in detail
    stale = client.post(url, {"expected_revision": 0, "value": "DEMO ZZ 778899", "reason": ""})
    assert stale.status_code == 200 and "reload" in stale.context["form"].errors.as_text().lower()
    saved = client.post(
        url,
        {
            "expected_revision": 1,
            "value": "DEMO ZZ 778899",
            "issuer": "Example",
            "reason": "Spacing",
        },
    )
    assert saved.status_code == 302
    assert PatientIdentifier.objects.get(patient=patient, is_active=True).value == "DEMO ZZ 778899"


def test_the_correct_identifier_page_needs_the_permission(
    client, keeper, keeper_without_grant, billing, female, mrn
):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    url = reverse("patients:identifier-correct", args=[patient.identifiers.get().pk])
    for reader in (keeper_without_grant, billing):
        client.force_login(reader)
        assert client.get(url).status_code == 403 and client.post(url).status_code == 403
    assert not AccessRecord.objects.exists()


# --- R25: a correction's history reveals one detail at a time -----------------------------------


def test_a_history_reveal_displays_one_identifying_detail(client, keeper, female):
    patient = record_patient(keeper, female)
    services.update_patient(
        actor=keeper,
        patient_id=patient.pk,
        expected_revision=1,
        family_name="Demo-Revised",
        phone="555-0112",
        given_names="",
        reason="Correct details",
    )
    correction = PatientCorrection.objects.get(patient=patient)
    entry = [e for e in patient_history(keeper, patient.pk) if e["reveals"]][0]
    assert [reveal["detail"] for reveal in entry["reveals"]] == ["name", "phone"]
    client.force_login(keeper)
    shown = []
    for detail, value in (("name", FAMILY), ("phone", PHONE)):
        response = client.post(
            reverse("patients:correction-reveal", args=[correction.pk, detail]),
            headers={"HX-Request": "true"},
        )
        assert response.status_code == 200 and "no-store" in response["Cache-Control"]
        body = response.content.decode()
        assert value in body
        assert sum(other in body for other in (FAMILY, PHONE, "Demo-Revised")) == 1
        shown.append(detail)
    assert (
        AccessRecord.objects.filter(
            account=keeper, kind=AccessKind.REVEALED, object_id=str(correction.pk)
        ).count()
        == 2
    )
    # A detail the correction did not change is not there to reveal.
    assert (
        client.post(
            reverse("patients:correction-reveal", args=[correction.pk, "address"])
        ).status_code
        == 404
    )
    assert AccessRecord.objects.filter(account=keeper, object_id=str(correction.pk)).count() == 2


# --- V3: labels in the history stay as they were -------------------------------------------------


def test_historical_sex_label_survives_catalog_rename(client, keeper, supervisor, female, male):
    original_label = female.name
    patient = record_patient(keeper, female)
    services.update_patient(
        actor=keeper, patient_id=patient.pk, expected_revision=1, sex=male, reason="Correct"
    )
    update_sex_value(
        actor=supervisor,
        sex_value_id=female.pk,
        expected_revision=female.revision,
        reason="Rename local vocabulary",
        name="Example renamed catalog value",
    )
    correction = PatientCorrection.objects.get(patient=patient)
    assert correction.sex_name == original_label
    entry = [e for e in patient_history(keeper, patient.pk) if e["changes"]][0]
    assert ("Sex", original_label, male.name) in entry["changes"]


def test_historical_scheme_name_survives_a_rename(keeper, supervisor, female, mrn):
    patient = record_patient(keeper, female, [(mrn, "", IDENTIFIER)])
    update_scheme(
        actor=supervisor,
        scheme_id=mrn.pk,
        expected_revision=mrn.revision,
        reason="Renamed",
        name="Example renamed scheme",
    )
    titles = [e["title"] for e in patient_history(keeper, patient.pk)]
    assert f"Identifier added: {mrn.name}" in titles


# --- V4: a starter the laboratory keeps under an equivalent name -------------------------------


def test_local_starter_name_is_respected_on_rerun():
    local = IdentifierScheme.objects.create(
        kind="patient", code="LOCAL", name="MEDİCAL RECORD NUMBER", is_active=False
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT lower(%s) = lower(%s)", [local.name, "Medical record number"])
        (same_name,) = cursor.fetchone()
    result = setup_lab(
        lab_name="Example Verification",
        username="review-starter-owner",
        email="starter@example.invalid",
        password=PASSWORD,
    )
    rerun = setup_lab(username="review-starter-owner")
    local.refresh_from_db()
    assert not local.is_active
    assert IdentifierScheme.objects.filter(kind="patient", code="MRN").exists() != same_name
    assert not rerun.changed
    assert (result.warnings, rerun.warnings) == ([], [])


def test_a_starter_kept_under_another_case_is_not_added_again():
    IdentifierScheme.objects.create(kind="patient", code="OURS", name="MEDICAL RECORD NUMBER")
    setup_lab(
        lab_name="Example Verification",
        username="review-starter-owner2",
        email="starter2@example.invalid",
        password=PASSWORD,
    )
    assert not IdentifierScheme.objects.filter(kind="patient", code="MRN").exists()
    assert IdentifierScheme.objects.filter(kind="patient", code="HEALTH").exists()


def test_case_facts_use_the_day_given(keeper, female):
    from django.db import transaction

    from patients.services import hold_case_patient

    patient = record_patient(keeper, female)
    with transaction.atomic():
        held = hold_case_patient(
            actor=keeper, patient_id=patient.pk, collected_on=date(2026, 4, 16)
        )
    assert (held.age_range_upper_years, held.age_estimated) == (65, False)
