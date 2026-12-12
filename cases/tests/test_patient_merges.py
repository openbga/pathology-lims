"""Merging a duplicate patient record into the one kept (patients.merging), with the cases it
moves (cases.corrections.move_cases_for_merge): what moves, what stays, what is refused, and the
database's own rules. Synthetic data only."""

from datetime import date

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.utils import DatabaseError

from cases.models import Case, CaseCorrection, CorrectionKind
from cases.services import accession_case
from cases.tests import issued
from core.models import AuditEvent
from patients import merging
from patients.models import Patient, PatientIdentifier, PatientMerge
from patients.services import create_patient, set_patient_status

REASON = "The same invented person was registered twice at two receptions."
NAMES = (b"Zzcasefamily", b"Qqcasegiven", b"Zzduplicate", b"Qqduplicate")


@pytest.fixture
def duplicate(supervisor, female):
    """A second record of the invented patient (another spelling), with no case yet."""
    return Patient.objects.get(
        pk=create_patient(
            actor=supervisor,
            sex=female,
            family_name="Zzduplicate",
            given_names="Qqduplicate",
            birth_date=date(1970, 3, 15),
        ).pk
    )


def identifier(patient, scheme, value, actor, *, active=True):
    return PatientIdentifier.objects.create(
        patient=patient, scheme=scheme, value=value, created_by=actor, is_active=active
    )


def evidence(actor, kept, merged):
    return merging.merge_evidence(actor, kept.pk, merged.pk)


def merge(actor, kept, merged, *, token=None, reason=REASON):
    return merging.merge_patients(
        actor=actor,
        kept_id=kept.pk,
        merged_id=merged.pk,
        reason=reason,
        evidence=evidence(actor, kept, merged) if token is None else token,
    )


def counts():
    return (
        PatientMerge.objects.count(),
        CaseCorrection.objects.count(),
        Patient.objects.filter(merged_into__isnull=False).count(),
        AuditEvent.objects.count(),
    )


def test_a_merge_moves_cases_and_identifiers_and_keeps_the_merged_record(
    supervisor, accessioner, accession_args, patient, duplicate, mrn
):
    open_case = accession_case(actor=accessioner, **accession_args(patient=duplicate))
    cancelled = accession_case(actor=accessioner, **accession_args(patient=duplicate))
    stored = Case.objects.get(pk=cancelled.pk)
    issued.cancel_case(
        actor=accessioner,
        case_id=stored.pk,
        expected_revision=stored.revision,
        expected_patient=stored.patient_id,
        reason=REASON,
    )
    own = accession_case(actor=accessioner, **accession_args(patient=patient))
    identifier(patient, mrn, "MRN-SHARED-1", supervisor)
    identifier(duplicate, mrn, "MRN-SHARED-1", supervisor)  # held by both: stays behind
    moved_one = identifier(duplicate, mrn, "MRN-ONLY-2", supervisor)
    moved_inactive = identifier(duplicate, mrn, "MRN-OLD-3", supervisor, active=False)

    record = merge(supervisor, patient, duplicate)

    duplicate.refresh_from_db()
    patient.refresh_from_db()
    assert duplicate.merged_into_id == patient.pk and not duplicate.is_active
    assert patient.is_active
    assert record.kept_number == patient.number and record.merged_number == duplicate.number
    assert record.case_numbers == (open_case.number,)
    assert record.linked_case_numbers == (cancelled.number,)
    assert (record.identifiers_moved, record.identifiers_left) == (2, 1)
    assert Case.objects.get(pk=open_case.pk).patient_id == patient.pk
    assert Case.objects.get(pk=cancelled.pk).patient_id == duplicate.pk
    from cases.selectors import cases_for_patient

    assert set(cases_for_patient(supervisor, patient.pk)) == {open_case.pk, cancelled.pk, own.pk}
    assert Case.objects.get(pk=own.pk).revision == 1  # the kept record's own case untouched
    moves = CaseCorrection.objects.filter(merge_id=record.pk)
    assert moves.count() == 1
    assert {m.kind for m in moves} == {CorrectionKind.MOVE}
    assert {(m.from_patient_id, m.to_patient_id) for m in moves} == {(duplicate.pk, patient.pk)}
    assert Case.objects.get(pk=cancelled.pk).cancelled_at is not None
    assert set(
        PatientIdentifier.objects.filter(pk__in=[moved_one.pk, moved_inactive.pk]).values_list(
            "patient_id", flat=True
        )
    ) == {patient.pk}
    assert not PatientIdentifier.objects.get(patient=duplicate).is_active
    events = AuditEvent.objects.filter(
        action__in=[merging.MERGED_INTO, merging.MERGED_HERE]
    ).order_by("action")
    assert [e.action for e in events] == [merging.MERGED_HERE, merging.MERGED_INTO]
    for event in events:
        assert event.after["kept"] == patient.number
        assert event.after["merged"] == duplicate.number
        blob = repr((event.before, event.after, event.reason)).encode()
        assert not any(name in blob for name in NAMES)


def test_a_merge_with_no_cases_or_identifiers(supervisor, patient, duplicate):
    record = merge(supervisor, patient, duplicate)
    assert record.case_numbers == () and record.identifiers_moved == 0
    assert Patient.objects.get(pk=duplicate.pk).merged_into_id == patient.pk


def test_a_stale_page_merges_nothing(
    supervisor, accessioner, accession_args, patient, duplicate, mrn
):
    token = evidence(supervisor, patient, duplicate)
    identifier(duplicate, mrn, "MRN-LATE-9", supervisor)
    before = counts()
    with pytest.raises(ValidationError) as refused:
        merge(supervisor, patient, duplicate, token=token)
    assert refused.value.error_list[0].code == "changed"
    assert counts() == before
    # A case accessioned for the merged record meanwhile: refused too.
    token = evidence(supervisor, patient, duplicate)
    accession_case(actor=accessioner, **accession_args(patient=duplicate))
    with pytest.raises(ValidationError):
        merge(supervisor, patient, duplicate, token=token)
    # The kept record corrected meanwhile: refused.
    token = evidence(supervisor, patient, duplicate)
    from patients.services import update_patient

    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=Patient.objects.get(pk=patient.pk).revision,
        reason="Spelling of the invented name",
        given_names="Qqcasegivenb",
    )
    with pytest.raises(ValidationError):
        merge(supervisor, patient, duplicate, token=token)


def test_evidence_must_be_issued_to_this_supervisor_for_these_records(
    supervisor, make_user, patient, duplicate, female
):
    other = make_user("second-super", "supervisor", grant=True)
    third = Patient.objects.get(
        pk=create_patient(
            actor=supervisor, sex=female, family_name="Zzthird", birth_date=date(1990, 1, 1)
        ).pk
    )
    for token in (
        evidence(other, patient, duplicate),  # another supervisor's page
        evidence(supervisor, duplicate, patient),  # the records the other way round
        evidence(supervisor, patient, third),  # another pair
        "",
        "not a token",
        evidence(supervisor, patient, duplicate)[:-2] + "xx",
    ):
        with pytest.raises(ValidationError):
            merge(supervisor, patient, duplicate, token=token)
    assert not PatientMerge.objects.exists()


def test_refusals(supervisor, accessioner, make_user, patient, duplicate, female):
    with pytest.raises(PermissionDenied):
        merge(accessioner, patient, duplicate)
    with pytest.raises(ValidationError):
        merge(supervisor, patient, patient)
    # The kept record inactive.
    set_patient_status(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        is_active=False,
        reason="Registered in error",
    )
    with pytest.raises(ValidationError) as refused:
        merge(supervisor, patient, duplicate)
    assert merging.KEPT_INACTIVE in refused.value.messages
    # An inactive duplicate can be merged into an active record.
    record = merge(supervisor, duplicate, patient)
    assert record.merged_id == patient.pk
    # Merged already: neither side can take part again.
    third = Patient.objects.get(
        pk=create_patient(
            actor=supervisor, sex=female, family_name="Zzthird", birth_date=date(1990, 1, 1)
        ).pk
    )
    for kept, merged in ((third, patient), (patient, third)):
        with pytest.raises(ValidationError):
            merge(supervisor, kept, merged)


def test_a_demonstration_record_merges_only_with_one(supervisor, patient, female):
    from patients.services import _record_patient

    with transaction.atomic():
        demo_id = _record_patient(
            actor=supervisor,
            identifiers=(),
            confirm_duplicates=False,
            confirmation="",
            reason="",
            demonstration=True,
            sex=female,
            family_name="Zzdemonstration",
            birth_date=date(1970, 3, 15),
        )
    demo = Patient.objects.get(pk=demo_id)
    assert demo.is_demonstration
    with pytest.raises(ValidationError) as refused:
        merge(supervisor, patient, demo)
    assert merging.KINDS_DIFFER in refused.value.messages
    assert not PatientMerge.objects.exists()


def test_a_merged_record_takes_no_case_and_is_not_reactivated(
    supervisor, accessioner, accession_args, patient, duplicate
):
    merge(supervisor, patient, duplicate)
    with pytest.raises(ValidationError):
        accession_case(actor=accessioner, **accession_args(patient=duplicate))
    with pytest.raises(ValidationError):
        set_patient_status(
            actor=supervisor,
            patient_id=duplicate.pk,
            expected_revision=Patient.objects.get(pk=duplicate.pk).revision,
            is_active=True,
            reason="Try again",
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE patients_patient SET merged_into_id = %(kept)s, is_active = false "
        "WHERE id = %(merged)s",
        "UPDATE patients_patient SET is_active = true WHERE id = %(merged)s",
        "UPDATE patients_patient SET merged_into_id = NULL WHERE id = %(merged)s",
        "UPDATE patients_patientmerge SET reason = 'x'",
        "DELETE FROM patients_patientmerge",
        "UPDATE cases_case SET patient_id = %(merged)s",
        "UPDATE patients_patientidentifier SET patient_id = %(merged)s WHERE patient_id = %(kept)s",
    ],
)
def test_the_database_keeps_the_merge_rules(
    supervisor, accessioner, accession_args, patient, duplicate, female, mrn, statement
):
    from django.db import connection

    third = Patient.objects.get(
        pk=create_patient(
            actor=supervisor, sex=female, family_name="Zzthird", birth_date=date(1990, 1, 1)
        ).pk
    )
    accession_case(actor=accessioner, **accession_args(patient=patient))
    identifier(patient, mrn, "MRN-KEPT-4", supervisor)
    merge(supervisor, patient, duplicate)
    ids = {"kept": patient.pk, "merged": duplicate.pk}
    if statement.startswith("UPDATE patients_patient SET merged_into_id = %(kept)s"):
        ids = {"kept": patient.pk, "merged": third.pk}  # a fresh record, merged with no record
    with pytest.raises(DatabaseError) as error:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement, ids)
    assert error.value.__cause__.sqlstate in {"23514", "23001"}


def test_a_merge_ends_nothing_it_does_not_move(
    supervisor, accessioner, accession_args, patient, duplicate
):
    own = accession_case(actor=accessioner, **accession_args(patient=patient))
    merge(supervisor, patient, duplicate)
    assert not CaseCorrection.objects.filter(case_id=own.pk).exists()


def test_the_cases_hook_is_registered_once():
    assert [item.label for item in merging.CARRIED].count("cases") == 1


@pytest.mark.django_db(transaction=True)
def test_unapplying_the_merge_rules_is_refused_while_a_merge_exists(supervisor, patient, duplicate):
    from importlib import import_module

    from django.core.management import call_command
    from django.db import connection

    patients_guard = import_module("patients.migrations.0003_patient_merges").GUARD
    cases_guard = import_module("cases.migrations.0004_correction_merge").GUARD
    with connection.cursor() as cursor:  # an empty database reverses cleanly
        cursor.execute(patients_guard)
        cursor.execute(cases_guard)
    merge(supervisor, patient, duplicate)
    try:
        with pytest.raises(DatabaseError, match="stays applied"):
            call_command("migrate", "patients", "0002", interactive=False, verbosity=0)
    finally:
        call_command("migrate", interactive=False, verbosity=0)
    assert Patient.objects.get(pk=duplicate.pk).merged_into_id == patient.pk


@pytest.mark.parametrize(
    "reason",
    [None, "", "   ", "x" * 2001, 12],
    ids=["missing", "empty", "blank", "too long", "wrong type"],
)
def test_a_reason_is_enforced_by_the_service(supervisor, patient, duplicate, reason):
    before = counts()
    with pytest.raises(ValidationError) as refused:
        merge(supervisor, patient, duplicate, reason=reason)
    assert "reason" in refused.value.message_dict
    assert counts() == before


def test_renaming_a_sex_value_invalidates_the_comparison(supervisor, patient, duplicate, female):
    token = evidence(supervisor, patient, duplicate)
    female.name = "Renamed example"
    female.save(update_fields=["name"])
    with pytest.raises(ValidationError, match="comparison"):
        merge(supervisor, patient, duplicate, token=token)
    assert not PatientMerge.objects.exists()


def direct_merge(kept, merged, supervisor):
    return PatientMerge.objects.create(
        merged=merged,
        kept=kept,
        merged_number=merged.number,
        kept_number=kept.number,
        merged_by=supervisor,
        reason=REASON,
    )


def direct_link(kept, merged):
    Patient.objects.filter(pk=merged.pk).update(merged_into_id=kept.pk, is_active=False)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("length", [2, 3])
def test_no_cycle_can_commit_even_if_all_merge_records_precede_the_links(
    supervisor, female, patient, duplicate, length
):
    chain = [patient, duplicate]
    if length == 3:
        third = create_patient(actor=supervisor, sex=female, family_name="Zzthird")
        chain.append(Patient.objects.get(pk=third.pk))
    pairs = list(zip(chain, [*chain[1:], chain[0]], strict=True))
    with pytest.raises(IntegrityError, match="surviving record"), transaction.atomic():
        for kept, merged in pairs:
            direct_merge(kept, merged, supervisor)
        for kept, merged in pairs:
            direct_link(kept, merged)
    assert not PatientMerge.objects.exists()
    assert not Patient.objects.filter(merged_into__isnull=False).exists()


@pytest.mark.django_db(transaction=True)
def test_direct_merge_cannot_abandon_an_active_identifier(supervisor, patient, duplicate, mrn):
    identifier(duplicate, mrn, "ZZ-LEAVE", supervisor)
    with pytest.raises(IntegrityError, match="active identifier"), transaction.atomic():
        direct_merge(patient, duplicate, supervisor)
        direct_link(patient, duplicate)
    assert not PatientMerge.objects.exists()
    assert duplicate.identifiers.filter(is_active=True).exists()


def test_no_active_identifier_can_be_inserted_or_reactivated_on_a_merged_record(
    supervisor, patient, duplicate, mrn
):
    identifier(patient, mrn, "ZZ-COPY", supervisor)
    copy = identifier(duplicate, mrn, "ZZ-COPY", supervisor)
    merge(supervisor, patient, duplicate)
    with pytest.raises(IntegrityError, match="active identifier"), transaction.atomic():
        identifier(duplicate, mrn, "ZZ-LATER", supervisor)
    with pytest.raises(IntegrityError, match="active identifier"), transaction.atomic():
        PatientIdentifier.objects.filter(pk=copy.pk).update(is_active=True)
    assert not duplicate.identifiers.filter(is_active=True).exists()


def test_a_merge_cannot_move_a_demonstration_case_to_a_laboratory_patient(
    supervisor, accessioner, accession_args, patient, duplicate
):
    from patients.services import MOVE_DEMONSTRATION

    first = accession_case(actor=accessioner, **accession_args(patient=duplicate))
    mixed = accession_case(
        actor=accessioner, demonstration=True, **accession_args(patient=duplicate)
    )
    before = counts()
    with pytest.raises(ValidationError) as refused:
        merge(supervisor, patient, duplicate)
    assert refused.value.message_dict["patient"] == [MOVE_DEMONSTRATION]
    assert counts() == before
    assert set(Case.objects.filter(patient=duplicate).values_list("pk", flat=True)) == {
        first.pk,
        mixed.pk,
    }


def test_both_merge_histories_mark_demonstration_numbers(
    client, supervisor, accessioner, accession_args, female, mrn
):
    from django.urls import reverse

    from patients.services import _record_patient

    def demo(family):
        pk = _record_patient(
            actor=supervisor,
            identifiers=(),
            confirm_duplicates=False,
            confirmation="",
            reason="",
            demonstration=True,
            sex=female,
            family_name=family,
        )
        return Patient.objects.get(pk=pk)

    kept = demo("Zzdemoone")
    source = demo("Zzdemotwo")
    identifier(source, mrn, "ZZ-DEMO-1", supervisor)
    moved = accession_case(actor=accessioner, demonstration=True, **accession_args(patient=source))
    merge(supervisor, kept, source)
    client.force_login(supervisor)
    for record in (source, kept):
        page = client.get(reverse("patients:detail", args=[record.pk]))
        text = page.content.decode()
        assert f"{source.number} (demonstration) merged into {kept.number} (demonstration)" in text
        assert (
            f"Moved from {source.number} (demonstration) to {kept.number} (demonstration)" in text
        )
        assert (
            f"Open cases moved to {kept.number} (demonstration): {moved.number} (demonstration)"
            in text
        )


def test_identifier_actions_stay_on_the_record_that_held_it_at_the_time(
    supervisor, billing, patient, duplicate, female, mrn
):
    from patients.history import patient_history
    from patients.services import add_identifier, set_identifier_status

    final = Patient.objects.get(
        pk=create_patient(actor=supervisor, sex=female, family_name="Zzfinal").pk
    )
    original = add_identifier(
        actor=supervisor, patient_id=duplicate.pk, scheme=mrn, value="ZZ-HISTORY-1"
    )
    first = merge(supervisor, patient, duplicate)
    set_identifier_status(
        actor=supervisor,
        identifier_id=original.pk,
        expected_revision=2,
        is_active=False,
        reason="Inactive at the intermediate record.",
    )
    second = merge(supervisor, final, patient)
    set_identifier_status(
        actor=supervisor,
        identifier_id=original.pk,
        expected_revision=4,
        is_active=True,
        reason="Restored at the current record.",
    )
    events = AuditEvent.objects.filter(
        action=merging.IDENTIFIER_MERGED,
        object_id=str(original.pk),
        object_type="patients.patientidentifier",
    ).order_by("occurred_at", "pk")
    assert [event.after["merge"] for event in events] == [first.pk, second.pk]

    def changes(record):
        return [
            (event["title"], event["detail"])
            for event in patient_history(billing, record.pk)
            if event["title"].startswith("Identifier")
        ]

    one = ("Identifier moved by a merge", f"Moved from {duplicate.number} to {patient.number}.")
    two = ("Identifier moved by a merge", f"Moved from {patient.number} to {final.number}.")
    assert changes(duplicate) == [(f"Identifier added: {mrn.name}", None), one]
    assert changes(patient) == [one, (f"Identifier deactivated: {mrn.name}", None), two]
    assert changes(final) == [two, (f"Identifier reactivated: {mrn.name}", None)]


@pytest.mark.django_db(transaction=True)
def test_a_direct_merge_cannot_leave_an_open_case_at_commit(
    supervisor, patient, duplicate, accessioner, accession_args
):
    case = accession_case(actor=accessioner, **accession_args(patient=duplicate))
    before = counts()
    linked = False
    with pytest.raises(IntegrityError, match="leave an open case"), transaction.atomic():
        direct_merge(patient, duplicate, supervisor)
        direct_link(patient, duplicate)
        linked = True
    assert linked  # The constraint waits for all moves, even when a writer bypasses the service.
    assert counts() == before
    duplicate.refresh_from_db()
    assert duplicate.merged_into_id is None and duplicate.is_active
    assert Case.objects.get(pk=case.pk).patient_id == duplicate.pk
    saved = merge(supervisor, patient, duplicate)
    assert saved.case_numbers == (case.number,)
    assert Case.objects.get(pk=case.pk).patient_id == patient.pk


@pytest.mark.django_db(transaction=True)
def test_merge_guard_permits_a_cancelled_case_to_remain_on_the_merged_record(
    supervisor, patient, duplicate, accessioner, accession_args
):
    case = accession_case(actor=accessioner, **accession_args(patient=duplicate))
    issued.cancel_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=1,
        expected_patient=duplicate.pk,
        reason=REASON,
    )
    frozen = Case.objects.values().get(pk=case.pk)
    with transaction.atomic():
        direct_merge(patient, duplicate, supervisor)
        direct_link(patient, duplicate)
    assert Case.objects.values().get(pk=case.pk) == frozen
    assert Patient.objects.get(pk=duplicate.pk).merged_into_id == patient.pk


@pytest.mark.django_db(transaction=True)
def test_merge_case_guard_reverses_cleanly_until_a_merge_moves_a_case(
    supervisor, patient, duplicate, accessioner, accession_args
):
    from django.core.management import call_command
    from django.db import connection

    def installed():
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT to_regprocedure('cases_merge_leaves_no_open_case()') IS NOT NULL,
                       EXISTS (SELECT 1 FROM pg_trigger
                               WHERE tgrelid = 'patients_patientmerge'::regclass
                                 AND tgname = 'cases_merge_leaves_no_open_case'
                                 AND tgdeferrable AND tginitdeferred)
            """)
            return cursor.fetchone()

    case = accession_case(actor=accessioner, **accession_args(patient=duplicate))
    assert installed() == (True, True)
    try:
        call_command("migrate", "cases", "0003", interactive=False, verbosity=0)
        assert installed() == (False, False)
    finally:
        call_command("migrate", interactive=False, verbosity=0)
    assert installed() == (True, True)
    saved = merge(supervisor, patient, duplicate)
    try:
        with pytest.raises(DatabaseError, match="0004_correction_merge stays applied"):
            call_command("migrate", "cases", "0003", interactive=False, verbosity=0)
        assert installed() == (True, True)
        assert CaseCorrection.objects.get(case_id=case.pk).merge_id == saved.pk
    finally:
        call_command("migrate", interactive=False, verbosity=0)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_a_direct_merge_cannot_check_cases_with_an_old_snapshot(
    supervisor, patient, duplicate, level
):
    from django.db import connection

    with pytest.raises(DatabaseError, match="requires READ COMMITTED"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
        direct_merge(patient, duplicate, supervisor)
        direct_link(patient, duplicate)
    assert not PatientMerge.objects.exists()
