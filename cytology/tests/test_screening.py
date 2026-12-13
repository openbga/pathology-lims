"""Who may record, supersede and review a preparation, with synthetic data only."""

import json
from dataclasses import asdict

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from cases.tests import issued
from core.models import AuditEvent
from cytology import coverage, screening
from cytology.models import PartRecord, Screening, ScreeningSlide
from cytology.screening import preparations, record_screening
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import done
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.services import assign_case

from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import details, direct, form, rows, screen

pytestmark = pytest.mark.django_db


def test_screening_records_the_held_author_and_patient(
    screener, cyto_case, cyto_parts, checked_direct, pathologist, supervisor, patient
):
    user, case = screener, cyto_case
    part_record = PartRecord.objects.get(part=cyto_parts[0])
    # The acting object is stale. Persist the account as read under its lock.
    User.objects.filter(pk=user.pk).update(first_name="Synthetic", last_name="Reader")
    claim = form(user, case)
    assert len(claim["evidence"]) == 64 and user.username not in claim["evidence"]
    record = record_screening(**claim, notes="  Internal synthetic note.  ")
    assert record.recorder == "Synthetic Reader" and record.recorded_by_id == user.pk
    assert record.patient_id == patient.pk and record.part_record_id == part_record.pk
    assert record.case_id == case.pk and record.slide_id == checked_direct.pk
    assert record.part_revision == cyto_parts[0].revision
    assert record.recorded_at >= max(part_record.recorded_at, checked_direct.checked_at)
    assert record.action == "screen" and record.number == 1 and record.previous_id is None
    assert record.notes == "Internal synthetic note."
    assert list(record.slides.values_list("slide_id", "revision")) == [
        (checked_direct.pk, checked_direct.revision)
    ]
    event = AuditEvent.objects.get(object_type="cytology.screening", object_id=str(record.pk))
    assert event.action == "cytology.screened" and event.actor_id == user.pk
    assert event.before == {} and event.reason == ""
    assert event.after == {
        "case": case.pk,
        "part": cyto_parts[0].pk,
        "part_record": part_record.pk,
        "slide": checked_direct.pk,
        "block": None,
        "number": 1,
        "previous": None,
    }
    User.objects.filter(pk=user.pk).update(first_name="Later")
    for reader in (pathologist, supervisor):
        row = rows(reader, case)["A-1"]
        assert row.current == row.head == row.history[0]
        assert row.current.recorder == "Synthetic Reader" and row.current.notes == record.notes
        assert row.current.slides == row.slides and row.slide_count == row.current.slide_count == 1
        assert not row.evidence and not row.correction_evidence and not row.void_evidence
        assert "patient" not in str(asdict(row))
        with pytest.raises(PermissionDenied):
            record_screening(**(claim | {"actor": reader}))
    with pytest.raises(ValidationError) as refused:
        record_screening(**claim)
    assert refused.value.code == "stale" and Screening.objects.count() == 1


def test_scope_and_author_are_checked_again(
    cyto_case, screener, checked_direct, billing, histotechnologist, make_user, clinic
):
    claim = form(screener, cyto_case)
    portal = make_user("portal-screening", client=clinic)
    owner = make_user("owner-no-role", is_superuser=True)
    for denied in (billing, histotechnologist, portal, owner, None):
        with pytest.raises(PermissionDenied):
            preparations(denied, cyto_case.pk)
        with pytest.raises(PermissionDenied):
            record_screening(**(claim | {"actor": denied}))
    administrator = make_user("screening-admin", "admin")
    with pytest.raises(ValidationError) as refused:
        record_screening(**(claim | {"actor": administrator}))
    assert refused.value.code == "stale"
    User.objects.filter(pk=screener.pk).update(is_active=False)
    with pytest.raises(PermissionDenied):
        preparations(screener, cyto_case.pk)
    with pytest.raises(PermissionDenied):
        record_screening(**claim)
    assert not Screening.objects.exists()
    assert screen(administrator, cyto_case).recorded_by_id == administrator.pk


def test_only_the_author_can_correct_or_void_and_every_append_advances_work(
    cyto_case, screener, checked_direct, make_user
):
    case, user = cyto_case, screener
    other = make_user("another-screener", "cytotechnologist")
    assert coverage.screening_work(case.pk) == 1
    first = screen(user, case, notes="First review.")
    own = rows(user, case)["A-1"]
    assert not own.evidence and own.correction_evidence and own.void_evidence
    second = rows(other, case)["A-1"]
    assert second.evidence and not second.correction_evidence and not second.void_evidence
    correction = form(user, case, action="correct")
    reason = "Corrected an internal note."
    for change in (
        {"notes": "Revised."},
        {"reason": reason, "notes": "First review."},
        {"reason": reason, "action": "void"},
        {"reason": reason, "actor": other},
        {"reason": " "},
        {"reason": "x" * 1001},
        {"reason": 1},
    ):
        with pytest.raises(ValidationError):
            record_screening(**(correction | change))
    corrected = record_screening(**correction, reason=reason, notes="Revised.")
    assert corrected.previous_id == first.pk and corrected.action == "correct"
    assert corrected.recorded_at >= first.recorded_at
    with pytest.raises(ValidationError):
        record_screening(**correction, reason=reason)
    with pytest.raises(ValidationError):
        screen(user, case, action="void", reason="Synthetic.", notes="No extra notes.")
    voided = screen(user, case, action="void", reason="This screening was entered in error.")
    assert not voided.slides.exists()
    row = rows(user, case)["A-1"]
    assert row.pending and not row.blocked and not row.current and row.evidence
    assert row.head.action == "void" and row.history[1].notes == "Revised."
    assert row.history[2].notes == "First review."
    with pytest.raises(ValidationError):
        screen(other, case)
    latest = screen(other, case, reason="Fresh record after void.")
    assert latest.notes == "" and latest.previous_id == voided.pk and latest.number == 4
    assert coverage.screening_work(case.pk) == 5
    assert rows(other, case)["A-1"].current.recorded_by_id == other.pk
    events = AuditEvent.objects.filter(object_type="cytology.screening").order_by("after__number")
    assert list(events.values_list("action", flat=True)) == [
        "cytology.screened",
        "cytology.screening_corrected",
        "cytology.screening_voided",
        "cytology.screened",
    ]
    text = json.dumps(list(events.values("before", "after", "reason")))
    for item in (reason, latest.reason, first.notes, corrected.notes, voided.reason):
        assert item not in text


def test_new_author_can_document_their_own_work_after_the_previous_author_leaves(
    cyto_case, screener, checked_direct, make_user
):
    first = screen(screener, cyto_case, notes="Only the first person's note.")
    User.objects.filter(pk=screener.pk).update(is_active=False)
    user = make_user("new-reader", "cytotechnologist")
    row = rows(user, cyto_case)["A-1"]
    assert row.current.pk == first.pk and row.evidence
    with pytest.raises(ValidationError):
        screen(user, cyto_case)
    new = screen(user, cyto_case, reason="New review by a different reader.")
    assert new.previous_id == first.pk and new.action == "screen" and new.notes == ""
    assert new.recorded_by_id == user.pk
    assert rows(user, cyto_case)["A-1"].history[1].recorded_by_id == screener.pk


def test_a_move_out_and_back_invalidates_coverage(
    cyto_case, screener, checked_direct, supervisor, patient, other_patient
):
    first = screen(screener, cyto_case)
    stale = form(screener, cyto_case, action="correct", notes="Correction.", reason="Old form.")
    move(supervisor, cyto_case.pk, other_patient)
    assert rows(screener, cyto_case)["A-1"].changed
    move(supervisor, cyto_case.pk, patient)
    row = rows(screener, cyto_case)["A-1"]
    assert row.changed and row.pending and row.head.pk == first.pk
    with pytest.raises(ValidationError) as refused:
        record_screening(**stale)
    assert refused.value.code == "stale"
    second = screen(screener, cyto_case, reason="New review after case moves.")
    assert first.patient_id == second.patient_id == patient.pk
    assert first.move_sequence < second.move_sequence
    move(supervisor, cyto_case.pk, other_patient)
    third = screen(screener, cyto_case, reason="New review after a correction.")
    first.refresh_from_db()
    assert first.patient_id == patient.pk and third.patient_id == other_patient.pk


def test_one_preparation_one_case_and_valid_text(
    checked_direct,
    screener,
    cyto_case,
    cyto_parts,
    he,
    accession_args,
    accessioner,
    nongyn,
    histotechnologist,
):
    case, user = cyto_case, screener
    plain = accession_case(actor=accessioner, **accession_args())
    other = accession_case(actor=accessioner, **accession_args(case_type=nongyn))
    assert preparations(user, plain.pk) == ()
    another = direct(user, cyto_parts[0], he)
    done(histotechnologist, case, another)
    claim = form(user, case)
    for change in (
        {"slide_id": None},
        {"block_id": 1},
        {"slide_id": True},
        {"slide_id": another.pk},
        {"case_id": plain.pk},
        {"case_id": other.pk},
        {"evidence": None},
        {"evidence": "x" * 64},
        {"evidence": "é" * 64},
        {"action": "edit"},
        {"action": []},
        {"action": "void"},
        {"notes": "n" * 4001},
        {"notes": "invalid\0"},
        {"notes": 6},
        {"reason": "Unexpected on first entry."},
    ):
        with pytest.raises(ValidationError):
            record_screening(**(claim | change))
    assert not Screening.objects.exists()
    assert len(record_screening(**claim, notes="n" * 4000).notes) == 4000


def test_recheck_case_holds_assignment_and_source_before_recording(
    checked_direct, screener, cyto_case, cyto_parts, accessioner, reason, supervisor, pathologist
):
    user, case = screener, cyto_case
    stale = form(user, case)
    issue = raised(accessioner, case, reason)
    with pytest.raises(ValidationError):
        record_screening(**stale)
    while_held = form(user, case)
    decided(accessioner, issue)
    with pytest.raises(ValidationError):
        record_screening(**while_held)
    with pytest.raises(ValidationError):
        record_screening(**stale)
    before_assignment = form(user, case)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None)
    with pytest.raises(ValidationError):
        record_screening(**before_assignment)
    held = raised(accessioner, case, reason)
    first = screen(user, case)
    decided(accessioner, held)
    assert rows(user, case)["A-1"].current.pk == first.pk
    issued.correct_part(
        actor=accessioner,
        case_id=case.pk,
        part_id=cyto_parts[0].pk,
        site_text="Corrected synthetic source.",
        reason="Source corrected.",
    )
    item = rows(user, case)["A-1"]
    assert item.changed and item.evidence
    refreshed = screen(user, case, reason="New review of the corrected part.")
    assert refreshed.part_record_id == first.part_record_id
    assert refreshed.part_revision > first.part_revision
    details(user, cyto_parts[0], "Updated observation.", "Revised details.")
    assert rows(user, case)["A-1"].changed


def test_rollback_removes_the_screening_roster_and_audit(
    cyto_case, screener, checked_direct, monkeypatch
):
    claim = form(screener, cyto_case)
    audit = screening.record_event

    def fail(**event):
        audit(**event)
        assert ScreeningSlide.objects.exists()
        raise RuntimeError("Test interruption")

    monkeypatch.setattr(screening, "record_event", fail)
    with pytest.raises(RuntimeError, match="interruption"):
        record_screening(**claim)
    assert not Screening.objects.exists() and not ScreeningSlide.objects.exists()
    assert not AuditEvent.objects.filter(object_type="cytology.screening").exists()


def test_closed_case_reads_history_without_permitting_a_change(
    cyto_case, screener, checked_direct, accessioner
):
    first = screen(screener, cyto_case)
    old = form(screener, cyto_case, action="void", reason="Previous action.")
    issued.cancel_case(actor=accessioner, case_id=cyto_case.pk, reason="Duplicate example.")
    with pytest.raises(ValidationError) as refused:
        record_screening(**old)
    assert refused.value.code == "closed"
    row = rows(screener, cyto_case)["A-1"]
    assert row.head.pk == first.pk and not row.void_evidence and not row.correction_evidence
    assert row.blocked
