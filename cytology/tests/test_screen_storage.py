"""Only complete, current, attributed screenings can enter or remain in storage."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from cases.tests import issued
from core.models import AuditEvent
from core.signoffs import name_of
from cytology import screening
from cytology.models import PartRecord, Screening, ScreeningSlide
from cytology.screening import record_screening
from histology.tests.conftest import he as he
from histology.tests.test_staining_services import check, cut, done, reject, stain
from referrals import dispatch
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import sending

from .screen_helpers import block, details, direct, form, screen
from .screen_helpers import checked_direct as checked_direct

pytestmark = pytest.mark.django_db


def direct_values(user, case, slide):
    part = slide.part
    return {
        "case_id": case.pk,
        "case_revision": case.revision,
        "patient_id": case.patient_id,
        "move_sequence": 0,
        "part_id": part.pk,
        "part_revision": part.revision,
        "part_record_id": PartRecord.objects.get(part=part).pk,
        "slide_id": slide.pk,
        "preparation_revision": slide.revision,
        "number": 1,
        "action": "screen",
        "recorded_by": user,
        "recorder": name_of(user),
    }


def refused(fields, **changes):
    # Immediate eligibility failure, before a missing audit could mask a defect.
    with pytest.raises(IntegrityError), transaction.atomic():
        Screening.objects.create(**(fields | changes))


def test_direct_insert_checks_ancestry_revision_author_closure_and_checked_material(
    screener, cyto_case, cyto_parts, checked_direct, he, histotechnologist, billing, accessioner
):
    user, case = screener, cyto_case
    fields = direct_values(user, case, checked_direct)
    other_record = details(user, cyto_parts[1])
    unchecked = direct(user, cyto_parts[0], he)
    cell = block(user, cyto_parts[0])
    for change in (
        {"case_revision": 0},
        {"patient_id": 2**61},
        {"move_sequence": 1},
        {"part_id": cyto_parts[1].pk},
        {"part_revision": 0},
        {"part_record_id": other_record.pk},
        {"slide_id": None},
        {"block_id": cell.pk},
        {"slide_id": None, "block_id": cell.pk},
        {"preparation_revision": 1},
        {"slide_id": unchecked.pk, "preparation_revision": 1},
        {"number": 2},
        {"action": "void"},
        {"action": "correct"},
        {"recorded_by": billing, "recorder": name_of(billing)},
        {"recorder": "Invented substitute name"},
        {"notes": "\u00a0"},
        {"recorded_at": timezone.now() - timedelta(days=1)},
        {"recorded_at": timezone.now() + timedelta(days=1)},
    ):
        refused(fields, **change)
    reject(histotechnologist, case, checked_direct, to_cut_again=False)
    checked_direct.refresh_from_db()
    refused(fields, preparation_revision=checked_direct.revision)
    done(histotechnologist, case, unchecked)
    unchecked.refresh_from_db()
    issued.cancel_case(actor=accessioner, case_id=case.pk, reason="Cancelled example.")
    case.refresh_from_db()
    refused(direct_values(user, case, unchecked))
    assert not Screening.objects.exists()


def test_unavailable_and_superseded_records_are_refused_even_without_form_evidence(
    screener, cyto_case, cyto_parts, checked_direct, outside, supervisor
):
    user, case = screener, cyto_case
    fields = direct_values(user, case, checked_direct)
    updated = details(user, cyto_parts[0], "Updated observation.", "Revised entry.")
    refused(fields)
    dispatch.send(**sending(supervisor, case, outside, checked_direct))
    with pytest.raises(IntegrityError, match="return"), transaction.atomic():
        Screening.objects.create(**(fields | {"part_record_id": updated.pk}))


def test_children_and_parents_are_immutable_and_only_the_database_can_capture_a_roster(
    screener, cyto_case, cyto_parts, histotechnologist, he
):
    user, case = screener, cyto_case
    details(user, cyto_parts[0])
    cell = block(user, cyto_parts[0])
    pair = cut(histotechnologist, case, cell, count=2)
    done(histotechnologist, case, *pair)
    record = screen(user, case, "A1")
    assert record.slides.count() == 2
    extra = cut(histotechnologist, case, cell)[0]
    done(histotechnologist, case, extra)
    with pytest.raises(IntegrityError, match="Only a new screening"), transaction.atomic():
        ScreeningSlide.objects.create(screening=record, slide=extra, revision=extra.revision)
    for statement in (
        "UPDATE cytology_screening SET notes = 'Changed'",
        "UPDATE cytology_screeningslide SET revision = 1",
        "DELETE FROM cytology_screeningslide",
        "DELETE FROM cytology_screening",
    ):
        with (
            pytest.raises(DatabaseError, match="Historical records cannot be updated or deleted"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(statement)
    assert set(record.slides.values_list("slide_id", flat=True)) == {s.pk for s in pair}


def test_a_single_successor_requires_its_current_head_author_and_reason(
    screener, cyto_case, checked_direct, make_user
):
    user, case = screener, cyto_case
    other = make_user("another-screen-author", "cytotechnologist")
    fields = direct_values(user, case, checked_direct)
    first = screen(user, case, notes="Original note.")
    refused(fields)
    next_row = fields | {
        "number": 2,
        "previous": first,
        "action": "correct",
        "notes": "Correction.",
        "reason": "Mistyped note.",
    }
    for change in (
        {"reason": ""},
        {"number": 3},
        {"previous": None},
        {"reason": "\u00a0"},
        {"action": "screen"},
        {"notes": first.notes},
        {"action": "void"},
        {"recorded_by": other, "recorder": name_of(other)},
        {"recorded_by": other, "recorder": name_of(other), "action": "void", "notes": ""},
    ):
        refused(next_row, **change)
    second = screen(user, case, action="correct", notes="Correction.", reason="Mistyped note.")
    refused(next_row, number=3, notes="Attempted fork.")
    third = screen(user, case, action="void", reason="No longer in use.")
    refused(next_row, number=4, previous=third, notes="Cannot correct a void.")
    assert second.previous_id == first.pk and third.previous_id == second.pk


def test_same_transaction_audit_must_match_without_notes_or_reasons(
    screener, cyto_case, checked_direct, monkeypatch
):
    fields = direct_values(screener, cyto_case, checked_direct)
    with pytest.raises(IntegrityError, match="audit"), transaction.atomic():
        Screening.objects.create(**fields)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS cytology_screen_audited IMMEDIATE")
    save_event = screening.record_event

    def leaked_note(**event):
        event["after"]["notes"] = "Rejected private text."
        save_event(**event)

    with monkeypatch.context() as patch:
        patch.setattr(screening, "record_event", leaked_note)
        with pytest.raises(IntegrityError, match="audit"):
            screen(screener, cyto_case)
    assert not Screening.objects.exists() and not ScreeningSlide.objects.exists()
    assert not AuditEvent.objects.filter(object_type="cytology.screening").exists()
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert screen(screener, cyto_case).pk


def test_database_clock_behind_a_slide_check_is_an_ordinary_refusal(
    screener, cyto_case, cyto_parts, he, histotechnologist, monkeypatch
):
    user, case = screener, cyto_case
    details(user, cyto_parts[0])
    slide = direct(user, cyto_parts[0], he)
    stain(histotechnologist, case, slide)
    future = timezone.now() + timedelta(hours=1)
    with monkeypatch.context() as patch:
        patch.setattr("histology.checking.timezone.now", lambda: future)
        check(histotechnologist, case, slide)
    with pytest.raises(ValidationError, match="clock") as refused:
        record_screening(**form(user, case))
    assert refused.value.code == "time_order"
    assert not Screening.objects.exists() and not ScreeningSlide.objects.exists()
    assert not AuditEvent.objects.filter(object_type="cytology.screening").exists()


def test_screenings_cannot_be_lost_on_migration_reversal(screener, cyto_case, checked_direct):
    record = screen(screener, cyto_case)
    drop = import_module("cytology.migrations.0003_screening").DROP
    with (
        pytest.raises(DatabaseError, match="retained"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(drop)
    assert Screening.objects.get() == record and record.slides.exists()


@pytest.mark.django_db(transaction=True)
def test_an_empty_screening_migration_reverses_and_reapplies():
    executor = MigrationExecutor(connection)
    original = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("cytology", "0002_part_records")])
        names = connection.introspection.table_names()
        assert "cytology_partrecord" in names and "cytology_screening" not in names
    finally:
        MigrationExecutor(connection).migrate(original)
    assert not Screening.objects.exists() and not ScreeningSlide.objects.exists()
