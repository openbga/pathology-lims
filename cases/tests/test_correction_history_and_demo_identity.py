"""The database's rules for correction history, and demonstration examples kept by their own
identity across a reseed, whichever release seeded them: the independent review's checks (CC-11,
CC-13, CC-16), adopted. Synthetic data only."""

from importlib import import_module
from io import StringIO

import pytest
from django.core.management import call_command
from django.db import DatabaseError, connection, transaction

from accounts.models import User
from cases import seed as case_seed
from cases.models import Case, CaseCorrection, Part
from cases.tests import issued
from cases.tests.conftest import PASSWORD
from consultations import selectors as outside
from consultations.services import correct_source
from core.models import AuditEvent
from emergency.models import EmergencyUse
from histology.models import Grossing, Slide
from signout.models import Assignment, Diagnosis

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def review_database(transactional_db, monkeypatch, settings):
    assert connection.vendor == "postgresql"
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", PASSWORD + "-admin")


def seed():
    call_command("seed_demo", stdout=StringIO(), stderr=StringIO(), verbosity=0)


def capture_work(case):
    return {
        "grossing": tuple(
            Grossing.objects.filter(part__case=case).order_by("pk").values_list("pk", flat=True)
        ),
        "slides": tuple(
            Slide.objects.filter(part__case=case).order_by("pk").values_list("pk", flat=True)
        ),
        "assignments": tuple(
            Assignment.objects.filter(case=case).order_by("pk").values_list("pk", flat=True)
        ),
        "emergency_uses": tuple(
            EmergencyUse.objects.filter(case=case).order_by("pk").values_list("pk", flat=True)
        ),
        # The signout seed drafts DEMO-REQ-003's diagnosis.
        "diagnoses": tuple(
            Diagnosis.objects.filter(case=case).order_by("pk").values_list("pk", flat=True)
        ),
    }


def correct(actor, case, reason, **changes):
    case.refresh_from_db()
    values = {
        "site": case.site_id,
        "ordering_clinician": case.ordering_clinician_id,
        "submitter_reference": case.submitter_reference,
        "priority": case.priority_id,
        "collected_on": case.collected_on,
        "collected_time": case.collected_time,
        "received_at": case.received_at,
        "received_by": case.received_by_id,
        "received_via": case.received_via,
        "clinical_history": case.clinical_history,
        "clinical_diagnosis": case.clinical_diagnosis,
        "requisition_codes": case.requisition_codes,
    }
    values.update(changes)
    return issued.correct_case(
        actor=actor,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=case.patient_id,
        reason=reason,
        **values,
    )


@pytest.mark.parametrize("legacy", [True, False], ids=["main-submission-ids", "new-submission-ids"])
def test_reseed_follows_original_accessioned_examples_after_reference_edits(legacy, monkeypatch):
    if legacy:
        # The main seed never supplied submission_id. Accession generated a UUID4 and wrote the
        # original submitter reference to its immutable accession event. It seeded no corrections.
        accession = case_seed.accession_receipt

        def legacy_accession(**values):
            values.pop("submission_id", None)
            return accession(**values)

        with monkeypatch.context() as previous:
            previous.setattr(case_seed, "accession_receipt", legacy_accession)
            previous.setattr(case_seed, "_seed_corrections", lambda ctx, actor: None)
            seed()
    else:
        seed()

    old_key, other_key = "DEMO-REQ-003", "DEMO-REQ-006"
    original = Case.objects.get(is_demonstration=True, submitter_reference=old_key)
    other = Case.objects.get(is_demonstration=True, submitter_reference=other_key)
    assert (original.submission_id.version, other.submission_id.version) == (
        (4, 4) if legacy else (5, 5)
    )
    for case, key in ((original, old_key), (other, other_key)):
        accession_event = AuditEvent.objects.get(
            object_type="cases.case", object_id=str(case.pk), action="case.accessioned"
        )
        assert accession_event.after["submitter_reference"] == key

    # Two normal visitor corrections between the upgrade and the next maintenance seed.
    actor = User.objects.get(username="demo_client_services")
    correct(
        actor,
        original,
        "Revised reference on the first requisition.",
        submitter_reference="REVISED-003",
    )
    correct(actor, other, "Reference supplied by the second clinic.", submitter_reference=old_key)
    initial = {case.pk: capture_work(case) for case in (original, other)}
    # This release's seeds add no work to a demonstration an earlier release seeded (CC-16). That
    # release's own seed, work included, is the review's test_review_v2_populated_upgrade.py: it
    # needs that commit in the clone, which the checks' shallow checkout lacks, so it stays with
    # the review.
    assert all(initial[original.pk].values()) != legacy
    assert not any(initial[other.pk].values())
    seed()
    assert {case.pk: capture_work(case) for case in (original, other)} == initial
    original.refresh_from_db()
    other.refresh_from_db()
    assert original.submitter_reference == "REVISED-003" and other.submitter_reference == old_key


def test_reseed_finishes_no_case_that_took_the_second_ready_cases_reference():
    """Histology's seed finishes DEMO-REQ-016 (stained and checked, ready for review) only in the
    run that made its histology, and finds it by its own identity: a case a visitor gave that
    reference is not grossed, cut or finished by the next seed, and the example keeps its state."""
    from cases.status import status_of

    seed()
    ready = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-016")
    waiting = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-007")
    reader = User.objects.get(username="demo_supervisor")
    assert status_of(reader, ready) == "ready_for_review"
    assert status_of(reader, waiting) == "accessioned"
    actor = User.objects.get(username="demo_client_services")
    correct(
        actor, ready, "Revised reference on the requisition.", submitter_reference="REVISED-016"
    )
    source = outside.latest_source(actor, waiting.pk)
    correct_source(
        actor=actor,
        case_id=waiting.pk,
        shown=outside.correction_evidence(actor, waiting.pk),
        reason="Reference the clinic supplied.",
        reference="DEMO-REQ-016",
        diagnosis=source.diagnosis,
        party=outside.source_party(actor, source.client_id, source.site_id, source.clinician_id),
    )
    initial = {case.pk: capture_work(case) for case in (ready, waiting)}
    assert initial[ready.pk]["grossing"] and initial[ready.pk]["slides"]
    incoming = tuple(
        outside.receipt_lines(actor, waiting.pk)
        .filter(slide_id__isnull=False)
        .order_by("slide_id")
        .values_list("slide_id", flat=True)
    )
    assert len(incoming) == 2
    assert initial[waiting.pk] == {
        "grossing": (),
        "slides": incoming,
        "assignments": (),
        "emergency_uses": (),
        "diagnoses": (),
    }
    seed()
    assert {case.pk: capture_work(case) for case in (ready, waiting)} == initial
    assert status_of(reader, ready) == "ready_for_review"
    assert status_of(reader, waiting) == "accessioned"


def test_service_batch_keeps_case_and_part_values_history_and_rollback_together():
    seed()
    case = Case.objects.get(is_demonstration=True, submitter_reference="DEMO-REQ-006")
    part = Part.objects.get(case=case)
    actor = User.objects.get(username="demo_client_services")
    original_history = case.clinical_history
    original_site = part.site_text
    start_revision = case.revision
    reason1, reason2 = "Additional page reviewed.", "Corrected site on additional page."
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT txid_current()")
        created_in = cursor.fetchone()[0]
        first = correct(
            actor, case, reason1, clinical_history="Synthetic history A", requisition_codes="SYN-A"
        )
        case.refresh_from_db()
        second = issued.correct_part(
            actor=actor,
            case_id=case.pk,
            part_id=part.pk,
            expected_revision=part.revision,
            expected_case_revision=case.revision,
            expected_patient=case.patient_id,
            reason=reason2,
            site_text="Synthetic site B",
            pieces=2,
        )
    rows = list(CaseCorrection.objects.filter(case=case).order_by("sequence"))
    assert [row.pk for row in rows] == [first.pk, second.pk]
    assert [row.sequence for row in rows] == [1, 2]
    assert [row.transaction_id for row in rows] == [created_in, created_in]
    assert first.recorded_at <= second.recorded_at
    assert first.before["clinical_history"] == original_history
    assert first.after["clinical_history"] == "Synthetic history A"
    assert first.after["requisition_codes"] == "SYN-A"
    assert (
        second.before["site_text"] == original_site
        and second.after["site_text"] == "Synthetic site B"
    )
    assert second.case_id == case.pk and second.part_id == part.pk
    for row, label, obj_id, action in (
        (first, "cases.case", case.pk, "case.corrected"),
        (second, "cases.part", part.pk, "part.corrected"),
    ):
        event = AuditEvent.objects.get(
            object_type=label, object_id=str(obj_id), action=action, reason=row.reason
        )
        assert row.recorded_by_id == event.actor_id == actor.pk
        assert event.after["correction"] == row.pk

    failed_reason = "Later review rolled back its change."
    with transaction.atomic():
        discarded = correct(
            actor, case, failed_reason, clinical_history="Synthetic tentative history"
        )
        assert discarded.sequence == 3 and discarded.transaction_id != created_in
        transaction.set_rollback(True)
    case.refresh_from_db()
    assert case.revision == start_revision + 1 and case.clinical_history == "Synthetic history A"
    assert not CaseCorrection.objects.filter(reason=failed_reason).exists()
    assert not AuditEvent.objects.filter(reason=failed_reason).exists()
    third = correct(
        actor, case, "Following review confirmed.", clinical_history="Synthetic history B"
    )
    assert third.sequence == 3 and third.transaction_id != created_in
    assert third.before["clinical_history"] == first.after["clinical_history"]


@pytest.mark.parametrize(
    ("level", "refused"),
    [
        ("READ UNCOMMITTED", False),
        ("READ COMMITTED", False),
        ("REPEATABLE READ", True),
        ("SERIALIZABLE", True),
    ],
)
def test_reverse_preflight_supports_only_fresh_statement_snapshots(level, refused):
    # The migration's preflight can run on empty tables without executing schema changes.
    assert not CaseCorrection.objects.exists()
    guard = import_module("cases.migrations.0003_corrections").GUARD
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL " + level)
        if refused:
            with pytest.raises(DatabaseError, match="READ COMMITTED") as failure:
                cursor.execute(guard)
            assert failure.value.__cause__.sqlstate == "23001"
        else:
            cursor.execute(guard)


@pytest.mark.parametrize(
    "table, detail_names",
    [
        (
            "cases_case",
            "site ordering_clinician submitter_reference priority collected_time received_at "
            "received_by received_via clinical_history clinical_diagnosis requisition_codes",
        ),
        (
            "cases_part",
            "site_text laterality procedure fixative containers pieces "
            "removed_at fixed_at container_label",
        ),
    ],
)
def test_installed_guard_covers_every_editable_detail(table, detail_names):
    from cases.models import Case, Part

    model = Case if table == "cases_case" else Part
    guard_name = table + "_detail_needs_correction"
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_functiondef(tgfoid), pg_get_triggerdef(oid) "
            "FROM pg_trigger WHERE tgname=%s",
            [guard_name],
        )
        body, trigger = cursor.fetchone()
    for name in detail_names.split():
        column = model._meta.get_field(name).column
        assert column in trigger
        clause = next(
            line
            for line in body.splitlines()
            if f"NEW.{column} IS DISTINCT FROM OLD.{column} " in line
        )
        assert f"c.fields ? '{name}'" in clause and "c.transaction_id = txid_current()" in clause
        assert "c.case_id = NEW." in clause
        assert ("c.part_id = NEW.id" in clause) == (model is Part)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_functiondef('cases_case_is_fixed()'::regprocedure)")
        fixed = cursor.fetchone()[0]
    assert "c.fields ? 'collected_on'" in fixed and "c.transaction_id = txid_current()" in fixed


def test_database_requires_history_for_each_individual_case_and_part_field(
    accession_args, accessioner, supervisor, clinician, clinic_site, stat, excision, formalin
):
    from datetime import time, timedelta

    from cases.services import accession_case

    case = Case.objects.get(pk=accession_case(actor=accessioner, **accession_args()).pk)
    part = case.parts.get()
    second_fixative = type(formalin).objects.create(code="SYN-B", name="Synthetic fixative B")
    case_changes = {
        "site_id": clinic_site.pk,
        "ordering_clinician_id": clinician.pk,
        "submitter_reference": "SYN-REV-19",
        "priority_id": stat.pk,
        "collected_time": time(8, 31),
        "received_at": case.received_at + timedelta(minutes=1),
        "received_by_id": supervisor.pk,
        "received_via": "mail",
        "clinical_history": "Reviewed synthetic requisition.",
        "clinical_diagnosis": "Synthetic narrative.",
        "requisition_codes": "SYN-1",
        "collected_on": case.collected_on - timedelta(days=1),
    }
    part_changes = {
        "site_text": "Synthetic second site",
        "laterality": "right",
        "procedure_id": excision.pk,
        "fixative_id": second_fixative.pk,
        "containers": part.containers + 1,
        "pieces": 2,
        "removed_at": case.received_at - timedelta(minutes=10),
        "fixed_at": case.received_at - timedelta(minutes=5),
        "container_label": "Invented second label",
    }
    for row, values in ((case, case_changes), (part, part_changes)):
        for field, value in values.items():
            original = getattr(row, field)
            assert original != value
            record = type(row).objects.filter(pk=row.pk)
            with pytest.raises(DatabaseError) as refused, transaction.atomic():
                record.update(**{field: value})
            assert refused.value.__cause__.sqlstate == "23514", field
            assert "correction" in str(refused.value).lower(), field
            assert record.values_list(field, flat=True).get() == original
    assert not CaseCorrection.objects.filter(case=case).exists()
