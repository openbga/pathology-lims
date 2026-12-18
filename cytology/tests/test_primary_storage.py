"""PostgreSQL checks actor, case, exact selections, timeline, attribution and custody."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from cases.tests.test_correction_services import cancel
from core.models import AccessRecord, AuditEvent
from core.signoffs import name_of
from cytology import primary
from cytology.models import GynecologyHistory, GynecologyScreen, GynecologyScreenSlide
from cytology.primary import primary_state, record_primary
from histology.models import Slide
from histology.tests.conftest import he as he
from histology.tests.test_staining_services import check, stain
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import raised

from .primary_helpers import choices, form, ready_case, revise, screen
from .screen_helpers import direct
from .test_primary import events
from .test_primary import marked as marked
from .test_primary import offered as offered

pytestmark = pytest.mark.django_db


def fields(user, case, selections):
    interpretation, adequacy = selections
    state = primary_state(case.pk)
    return {
        "case_id": case.pk,
        "case_revision": case.revision,
        "patient_id": case.patient_id,
        "recorded_by": user,
        "recorder": name_of(user),
        "number": 1,
        "action": "screen",
        "history_id": state.history_id,
        "move_sequence": state.move_sequence,
        "merge_sequence": state.merge_sequence,
        "hold_sequence": state.hold_sequence,
        "material_sequence": state.material_sequence,
        "interpretation_id": interpretation.pk,
        "adequacies": {str(key): adequacy.pk for key in state.part_ids},
    }


def refused(values, **overrides):
    # The insert itself must fail. Deferred audit or FK checks cannot hide a bad row.
    with pytest.raises(IntegrityError), transaction.atomic():
        GynecologyScreen.objects.create(**(values | overrides))


def test_insert_checks_scope_shape_and_revision_keys(
    marked, screener, supervisor, offered, billing, cyto_case, accessioner
):
    data = fields(screener, marked, offered)
    a, b = data["adequacies"]
    interpretation, adequacy = offered
    for invalid in (
        {"recorded_by": billing, "recorder": name_of(billing)},
        {"recorder": "Another name"},
        {"recorded_at": timezone.now() - timedelta(hours=1)},
        {"recorded_at": timezone.now() + timedelta(hours=1)},
        {"case_id": cyto_case.pk},
        {"case_revision": 0},
        {"patient_id": 2**61},
        {"move_sequence": 1},
        {"merge_sequence": 1},
        {"history_id": 2**61},
        {"hold_sequence": 7},
        {"material_sequence": 0},
        {"number": 2},
        {"reason": "No predecessor."},
        {"action": "void"},
        {"action": "correct"},
        {"interpretation_id": None},
        {"interpretation_id": adequacy.pk},
        {"interpretation_id": 2**61},
        {"adequacies": []},
        {"adequacies": {}},
        {"adequacies": {a: adequacy.pk}},
        {"adequacies": {a: adequacy.pk, "0" + b: adequacy.pk}},
        {"adequacies": {**data["adequacies"], "0": adequacy.pk}},
    ):
        refused(data, **invalid)
    for item in (
        str(adequacy.pk),
        float(adequacy.pk),
        None,
        True,
        [],
        {},
        2**65,
        interpretation.pk,
    ):
        refused(data, adequacies={a: adequacy.pk, b: item})
    updated = revise(supervisor, interpretation, position=5)
    refused(data)
    revise(supervisor, adequacy, is_active=False)
    refused(data, interpretation_id=updated.pk)
    other = choices(supervisor, suffix="B")
    live = fields(screener, marked, other)
    cancel(accessioner, marked)
    marked.refresh_from_db()
    refused(live, case_revision=marked.revision)
    assert not GynecologyScreen.objects.exists()


def test_current_case_conditions_are_checked_without_form_evidence(
    marked, offered, screener, histotechnologist, he, accessioner, reason
):
    additional = direct(screener, marked.parts.first(), he, kind="smear")
    refused(fields(screener, marked, offered))
    stain(histotechnologist, marked, additional)
    check(histotechnologist, marked, additional)
    raised(accessioner, marked, reason)
    refused(fields(screener, marked, offered))


def test_attribution_only_changes_on_a_new_screen_and_void_must_be_empty(
    marked, offered, screener, supervisor, make_user
):
    first = screen(screener, marked, *offered)
    other = make_user("alternate-author", "cytotechnologist")
    alternate = choices(supervisor, suffix="B")
    values = fields(screener, marked, alternate) | {
        "previous": first,
        "number": 2,
        "reason": "Updated selection.",
        "action": "correct",
    }
    for change in (
        {"reason": ""},
        {"reason": "\u00a0"},
        {"previous": None},
        {"number": 3},
        {"action": "screen"},
        {"action": "void"},
        {"action": "other"},
        {"interpretation_id": first.interpretation_id, "adequacies": first.adequacies},
        {"recorded_by": other, "recorder": name_of(other)},
        {
            "recorded_by": other,
            "recorder": name_of(other),
            "action": "void",
            "interpretation_id": None,
            "adequacies": {},
        },
    ):
        refused(values, **change)
    new = screen(other, marked, *alternate, reason="Independent work.")
    refused(values, number=3)
    void = screen(other, marked, action="void", reason="Set aside.")
    refused(values, number=4, previous=void, recorded_by=other, recorder=name_of(other))
    assert void.previous == new and new.previous == first


def test_roster_can_only_be_written_by_capture_and_never_changed(marked, offered, screener, he):
    first = screen(screener, marked, *offered)
    extra = direct(screener, marked.parts.first(), he, kind="smear")
    with pytest.raises(IntegrityError, match="Only a new screening"), transaction.atomic():
        GynecologyScreenSlide.objects.create(
            screening=first,
            part_id=extra.part_id,
            part_revision=1,
            slide=extra,
            revision=extra.revision,
            number=extra.number,
        )
    for statement in (
        "UPDATE cytology_gynecologyscreen SET reason = 'Replacement'",
        "UPDATE cytology_gynecologyscreenslide SET revision = 1",
        "DELETE FROM cytology_gynecologyscreenslide",
        "DELETE FROM cytology_gynecologyscreen",
    ):
        with (
            pytest.raises(DatabaseError, match="Historical records"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(statement)
    assert first.slides.count() == 2


def test_missing_inexact_and_failed_audit_roll_back_the_roster(
    marked, offered, screener, supervisor, monkeypatch
):
    data = fields(screener, marked, offered)
    with pytest.raises(IntegrityError, match="attributed history"), transaction.atomic():
        GynecologyScreen.objects.create(**data)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS cytology_primary_audited IMMEDIATE")
    real = primary.record_event
    args = form(screener, marked, *offered)
    for changes in (
        {"actor": supervisor},
        {"before": {"other": True}},
        {"action": "cytology.primary_voided"},
        {"reason": "Extra"},
        {"after": {"number": 1.0}},
        {"after": {"private": True}},
    ):

        def alter(*, changes=changes, **event):
            if "after" in changes:
                event["after"].update(changes["after"])
            else:
                event.update(changes)
            real(**event)

        monkeypatch.setattr(primary, "record_event", alter)
        with pytest.raises(IntegrityError, match="attributed history"):
            record_primary(**args)

    def interrupted(**event):
        real(**event)
        assert GynecologyScreenSlide.objects.count() == 2
        raise RuntimeError("Audit interrupted")

    monkeypatch.setattr(primary, "record_event", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        record_primary(**args)
    assert not events().exists() and not GynecologyScreen.objects.exists()
    assert not GynecologyScreenSlide.objects.exists()


def test_future_material_work_prevents_an_earlier_screening(
    marked, offered, screener, he, histotechnologist, monkeypatch
):
    slide = direct(screener, marked.parts.first(), he, kind="smear")
    stain(histotechnologist, marked, slide)
    later = timezone.now() + timedelta(hours=1)
    with monkeypatch.context() as patch:
        patch.setattr("histology.checking.timezone.now", lambda: later)
        check(histotechnologist, marked, slide)
    with pytest.raises(ValidationError, match="clock") as refused:
        screen(screener, marked, *offered)
    assert refused.value.code == "time_order"
    assert not events().exists() and not GynecologyScreenSlide.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_rejects_old_snapshots_even_for_direct_writes(marked, offered, screener):
    data = form(screener, marked, *offered)
    direct_values = fields(screener, marked, offered)
    for expected, writer in (
        (ValidationError, lambda: record_primary(**data)),
        (IntegrityError, lambda: GynecologyScreen.objects.create(**direct_values)),
    ):
        with pytest.raises(expected, match="READ COMMITTED"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            writer()


@pytest.mark.parametrize("trail", ["audit", "read"])
def test_reverse_guard_preserves_any_trail(screener, trail):
    target = {"object_type": "cytology.gynecologyscreen", "object_id": "1"}
    if trail == "audit":
        AuditEvent.objects.create(actor=screener, action="cytology.primary_screened", **target)
    else:
        AccessRecord.objects.create(
            account=screener, capacity="laboratory", kind="record", **target
        )
    guard = import_module("cytology.migrations.0006_primary").REVERSE_GUARD
    with (
        pytest.raises(DatabaseError, match="Refusing to unapply cytology.0006"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(guard)


@pytest.mark.django_db(transaction=True)
def test_upgrade_retains_prior_case_and_cannot_discard_new_screening(
    accessioner, accession_args, screener, histotechnologist, he, offered
):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    previous = [("cytology", "0005_gynecology_history")]
    try:
        executor.migrate(previous)
        case = ready_case(accessioner, accession_args, screener, histotechnologist, he)
        history = GynecologyHistory.objects.values().get()
        material = list(Slide.objects.order_by("pk").values())
        MigrationExecutor(connection).migrate(heads)
        assert GynecologyHistory.objects.values().get() == history
        assert list(Slide.objects.order_by("pk").values()) == material
        assert not GynecologyScreen.objects.exists() and not primary_state(case.pk).covered
        saved = screen(screener, case, *offered)
        with pytest.raises(DatabaseError, match="Refusing to unapply cytology.0006"):
            MigrationExecutor(connection).migrate(previous)
        assert GynecologyScreen.objects.get() == saved and saved.slides.count() == 2
    finally:
        MigrationExecutor(connection).migrate(heads)


def test_adequacy_correction_keeps_the_original_restriction_even_after_expansion(
    marked, screener, supervisor
):
    from .primary_helpers import grant

    grant(supervisor, screener)
    original, description = choices(supervisor, allow_release=False)
    first = screen(screener, marked, original, description)
    expanded = revise(supervisor, original, allow_release=True)
    reordered = revise(supervisor, description, position=1)
    _, different = choices(supervisor, suffix="DIFFERENT")
    correction = {"action": "correct", "reason": "Description corrected."}
    with pytest.raises(ValidationError) as error:
        screen(screener, marked, expanded, reordered, **correction)
    assert error.value.code == "unchanged"
    proposed = (
        fields(screener, marked, (expanded, reordered))
        | correction
        | {"previous_id": first.pk, "number": 2}
    )
    refused(proposed)
    refused(proposed, interpretation_id=original.pk)
    refused(proposed, adequacies={key: different.pk for key in first.adequacies})
    second = screen(screener, marked, expanded, different, **correction)
    assert second.interpretation_id == first.interpretation_id
    assert second.adequacies == {key: different.pk for key in first.adequacies}
    state = primary_state(marked.pk)
    assert state.covered and state.effective_interpretation_id == expanded.pk
    assert state.route == "confirmation"
    screen(screener, marked, action="void", reason="Withdrawn.")
    fresh = screen(screener, marked, expanded, different, reason="New reading.")
    assert fresh.interpretation_id == expanded.pk and primary_state(marked.pk).route == "direct"
