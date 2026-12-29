"""The database keeps a single valid history even for writers outside the services."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from cases.tests.test_correction_services import cancel, correct
from cases.tests.test_correction_services import other_patient as other_patient
from clients.models import ClinicianAffiliation
from clients.services import update_contact
from core.models import AuditEvent
from reports import calls
from reports.call_models import CallEntry
from reports.call_selectors import printable_calls
from reports.models import AmendmentContact, ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from reports.tests.test_amendment_contacts import person
from reports.tests.test_amendment_contacts import recording as telling
from reports.tests.test_call_history import REASON, raising, recording, retracting, voiding
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_database import guard, run
from reports.tests.test_review_round1_storage import (
    applied,
    archive,
    historical_archive,
    migrate,
    restore_release,
)

pytestmark = pytest.mark.django_db

MIGRATION = "0012_call_history"
STEP = timedelta(microseconds=1)


def insert(row):
    """Use the table's column names, leaving even model type conversion out of the write."""
    fields = [field.column for field in CallEntry._meta.fields if not field.primary_key]
    names = ", ".join(connection.ops.quote_name(name) for name in fields)
    slots = ", ".join(["%s"] * len(fields))
    run(f"INSERT INTO reports_callentry ({names}) VALUES ({slots})", [row[k] for k in fields])


def data(entry, **changes):
    return CallEntry.objects.values().get(pk=entry.pk) | changes


def valid(row):
    # Prove the comparison row is admissible. Change one fact at a time below.
    with transaction.atomic():
        insert(row)
        transaction.set_rollback(True)


def invalid(row, *changes):
    for delta in changes:
        with pytest.raises(IntegrityError) as err, transaction.atomic():
            insert(row | delta)
        assert err.value.__cause__.sqlstate in {"23514", "23505"}


def test_raw_writes_check_the_case_flags_and_staff_even_before_sign_out(
    assigned,
    another_case,
    signer,
    pathologist,
    accessioner,
    billing,
    other_patient,
    clinic_site,
    other_clinic,
    make_user,
):
    flag = calls.raise_finding(**raising(signer, assigned))
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        run("UPDATE reports_callentry SET description = 'Overwritten'")
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        run("DELETE FROM reports_callentry")
    accepted = data(flag, sequence=2, first_sequence=2)
    valid(accepted)
    admin = make_user("example-admin", "admin")
    invalid(
        accepted,
        {"case_id": another_case.pk},
        {"patient_id": other_patient.pk},
        {"client_id": other_clinic.pk},
        {"site_id": clinic_site.pk},
        {"assignment_id": None},
        {"latest_issue_id": 1},
        {"boundary_id": 1},
        {"kind": "unknown"},
        {"description": "\t\n"},
        {"description": "a" * 501},
        {"reason": REASON},
        {"recorded_by_name": "Someone else"},
        {"speaker_has_name": True},
        {"sequence": 1},
        {"sequence": 3, "first_sequence": 3},
        {"recorded_at": flag.recorded_at - STEP, "first_recorded_at": flag.recorded_at - STEP},
        {"first_sequence": 1},
        {"first_received_at": flag.first_received_at - STEP},
        {"first_recorded_at": flag.recorded_at - STEP},
        {"finding_id": flag.pk},
        {"message": "Extra"},
        {"read_back": False},
        {"kind": "retracted", "description": "", "reason": REASON},
        {"recorded_at": timezone.now() + timedelta(days=1)},
        *[
            {"recorded_by_id": person.pk, "recorded_by_name": person.username}
            for person in (pathologist, accessioner, admin, billing)
        ],
    )
    retract = data(
        flag, sequence=2, kind="retracted", description="", supersedes_id=flag.pk, reason=REASON
    )
    valid(retract)
    invalid(retract, {"description": "New"}, {"reason": ""}, {"reason": "a" * 2001})
    end = calls.retract_finding(**retracting(signer, flag))
    after = data(end, sequence=3)
    invalid(after, {}, {"supersedes_id": end.pk})
    cancel(accessioner, assigned)
    invalid(
        accepted,
        {
            "sequence": 3,
            "first_sequence": 3,
            "recorded_at": end.recorded_at,
            "first_recorded_at": end.recorded_at,
        },
    )


def test_raw_writes_require_exact_recipients_explicit_facts_and_immutable_episode_links(
    assigned,
    another_case,
    signer,
    accessioner,
    recipient,
    clinic,
    clinic_site,
    other_clinic,
    clinician,
    billing,
    make_user,
):
    flag = calls.raise_finding(**raising(signer, assigned))
    other_flag = calls.raise_finding(**raising(signer, assigned, "Separate finding."))
    other_case = calls.record_call(**recording(accessioner, another_case, recipient))
    first = calls.record_call(**recording(accessioner, assigned, recipient, flag=flag))
    second = data(first, sequence=4, first_sequence=4)
    valid(second)
    outside = person(other_clinic)
    wrong_site = person(clinic, site=clinic_site)
    portal = make_user("portal-account", client=clinic)
    invalid(
        second,
        {"kind": "attempt"},
        {"method": "email"},
        {"method": ""},
        {"read_back": None},
        {"message": "  "},
        {"message": "m" * 4001},
        {"description": "Extra"},
        {"reason": "Extra"},
        {"speaker_id": None},
        {"speaker_name": "Other speaker"},
        {"speaker_has_name": True},
        {"speaker_id": portal.pk, "speaker_name": portal.username},
        {"recorded_by_id": billing.pk, "recorded_by_name": billing.username},
        {"contact_id": None},
        {"recipient_name": "Other"},
        {"recipient_revision": 9},
        {"contact_id": outside.pk},
        {"contact_id": wrong_site.pk},
        {"recipient_site_id": clinic_site.pk},
        {"affiliation_id": clinician.affiliations.get().pk},
        {"clinician_id": clinician.pk},
        {"occurred_at": None},
        {"occurred_at": flag.recorded_at - STEP},
        {"occurred_at": first.recorded_at + STEP},
        {"finding_id": first.pk},
        {"finding_id": other_case.pk},
        {"case_id": another_case.pk, "assignment_id": None, "sequence": 2, "first_sequence": 2},
    )
    correction = data(
        first, sequence=4, supersedes_id=first.pk, kind="corrected", read_back=True, reason=REASON
    )
    valid(correction)
    invalid(
        correction,
        {"read_back": False},
        {"reason": ""},
        {"reason": "a" * 2001},
        {"reason": "\t"},
        {"supersedes_id": None},
        {"supersedes_id": other_case.pk},
        {"supersedes_id": flag.pk},
        {"finding_id": None},
        {"finding_id": other_flag.pk},
        {"first_sequence": 4},
        {"first_recorded_at": first.recorded_at - STEP},
        {"first_received_at": first.first_received_at - STEP},
        {"recorded_at": timezone.now(), "occurred_at": first.recorded_at + STEP},
    )
    void = calls.void_call(**voiding(accessioner, first))
    invalid(data(void, sequence=5), {}, {"message": "Not allowed"}, {"supersedes_id": void.pk})
    invalid(
        correction,
        {"sequence": 5, "recorded_at": void.recorded_at},
        {"sequence": 5, "supersedes_id": void.pk, "recorded_at": void.recorded_at},
    )
    end = calls.retract_finding(**retracting(signer, flag))
    invalid(
        second,
        {
            "sequence": 6,
            "first_sequence": 6,
            "recorded_at": end.recorded_at,
            "first_recorded_at": end.recorded_at,
        },
    )


def test_name_evidence_is_checked_and_a_directory_revision_alone_is_not_a_correction(
    case, accessioner, supervisor, make_user, recipient
):
    speaker = make_user("example-caller", "billing", first_name="Example", last_name="Caller")
    first = calls.record_call(**recording(accessioner, case, recipient, speaker_id=speaker.pk))
    assert first.speaker_has_name
    another = data(first, sequence=2, first_sequence=2)
    valid(another)
    invalid(another, {"speaker_has_name": False}, {"speaker_name": speaker.username})

    changed = update_contact(
        actor=supervisor,
        contact_id=recipient.pk,
        expected_revision=recipient.revision,
        reason=REASON,
        role="Office coordinator",
    )
    with pytest.raises(ValidationError, match="Change a communication"):
        calls.record_call(
            **recording(accessioner, case, changed, prior=first, speaker_id=speaker.pk)
        )
    revision = data(
        first,
        sequence=2,
        supersedes_id=first.pk,
        kind="corrected",
        reason=REASON,
        recipient_revision=changed.revision,
    )
    valid(revision | {"read_back": True})
    invalid(revision, {}, {"read_back": True, "recipient_revision": recipient.revision})


def test_raw_affiliation_and_ordering_route_must_match_even_after_a_return(
    case,
    supervisor,
    accessioner,
    clinician,
    clinic,
    clinic_site,
):
    whole = clinician.affiliations.get()
    other = ClinicianAffiliation.objects.create(
        clinician=clinician, client=clinic, site=clinic_site
    )
    first = calls.record_call(**recording(accessioner, case, affiliation_id=whole.pk))
    initial = data(first, sequence=2, first_sequence=2)
    valid(initial)
    invalid(
        initial,
        {"affiliation_id": other.pk},
        {"affiliation_revision": 99},
        {"recipient_revision": 99},
        {"recipient_name": "A different name"},
        {"recipient_site_id": clinic_site.pk},
        {"clinician_id": None},
    )
    correct(supervisor, case, details={"site": clinic_site.pk})
    back = correct(supervisor, case, details={"site": None})
    invalid(initial, {})
    new = initial | {
        "boundary_id": back.pk,
        "recorded_at": back.recorded_at,
        "first_recorded_at": back.recorded_at,
    }
    valid(new)
    invalid(
        data(first, boundary_id=back.pk, sequence=2, recorded_at=back.recorded_at),
        {"kind": "corrected", "reason": REASON, "supersedes_id": first.pk, "read_back": True},
    )
    assert not printable_calls(case.pk).entries


@pytest.mark.usefixtures("synthetic_pdf")
def test_raw_recording_never_predates_or_misstates_the_last_issued_version(drafted, signer):
    flag = calls.raise_finding(**raising(signer, drafted))
    issued = sign(signer, drafted)
    row = data(
        flag,
        sequence=2,
        first_sequence=2,
        latest_issue_id=issued.pk,
        recorded_at=issued.signed_at,
        first_recorded_at=issued.signed_at,
    )
    valid(row)
    invalid(
        row,
        {"latest_issue_id": None},
        {"recorded_at": issued.signed_at - STEP, "first_recorded_at": issued.signed_at - STEP},
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("synthetic_pdf")
def test_upgrade_preserves_prior_amendment_contacts_and_refuses_to_drop_call_history(
    drafted, signer, accessioner, recipient
):
    from reports.contacts import record_contact

    original = sign(signer, drafted)
    changed = amendment(signer, drafted, original)
    record_contact(**telling(accessioner, changed, recipient))
    archived = archive(ReportVersion, ReportFile, AmendmentContact, AuditEvent)
    previous = ("reports", "0011_amendment_contacts")
    historical = historical_archive(previous, *archived)
    latest = applied()
    with restore_release():
        migrate(previous)
        assert ("reports", MIGRATION) not in applied()
        assert historical == archive(*historical)
    assert latest == applied() and archived == archive(*archived)
    assert not CallEntry.objects.exists()
    flag = calls.raise_finding(**raising(signer, drafted))
    with restore_release():
        with pytest.raises(DatabaseError, match=r"Refusing to unapply reports\.0012"):
            migrate(previous)
        assert CallEntry.objects.values_list("pk", flat=True).get() == flag.pk
    assert latest == applied()


@pytest.mark.parametrize("action", calls.ACTIONS.values())
def test_guard_also_protects_an_audit_record_without_a_row(action, accessioner):
    AuditEvent.objects.create(
        actor=accessioner, object_type="cases.case", object_id="1", action=action
    )
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        run(guard("reports", MIGRATION))
