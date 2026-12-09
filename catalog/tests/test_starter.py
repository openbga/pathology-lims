"""The starter reference lists and their load by setup_lab."""

import pytest

from accounts.setup import setup_lab
from catalog import starter
from catalog.models import CaseType, Fixative, Priority, Procedure, SexValue
from catalog.starter import load_starter, missing_starter
from core.models import AuditEvent

pytestmark = pytest.mark.django_db

COUNTS = {CaseType: 4, Procedure: 5, Fixative: 4, Priority: 3, SexValue: 4}
TOTAL = sum(COUNTS.values())
PASSWORD = "a-long-unique-passphrase-93"


def load(actor, reason="Starter lists"):
    return load_starter(actor=actor, reason=reason)


def created_events():
    return AuditEvent.objects.filter(action__endswith=".created")


def test_the_starter_adds_every_row_with_an_audit_event(keeper):
    assert missing_starter()
    result = load(keeper, "Initial set-up")
    assert result.left_out == [] and len(result.added) == TOTAL
    for model, count in COUNTS.items():
        assert model.objects.count() == count
    events = created_events()
    assert events.count() == TOTAL
    assert {e.reason for e in events} == {"Initial set-up"}
    assert {e.actor for e in events} == {keeper}
    assert {e.action for e in events} == {
        "casetype.created",
        "procedure.created",
        "fixative.created",
        "priority.created",
        "sexvalue.created",
    }
    assert not missing_starter()


def test_the_starter_marks_the_default_priority_and_the_unknown_sex_value(keeper):
    load(keeper)
    assert list(Priority.objects.filter(is_default=True).values_list("code", flat=True)) == [
        "ROUTINE"
    ]
    assert list(SexValue.objects.filter(means_unknown=True).values_list("code", flat=True)) == ["U"]
    assert all(CaseType.objects.values_list("is_active", flat=True))
    assert CaseType.objects.get(code="SURG").prefix == "S"


def test_a_second_run_adds_nothing(keeper):
    load(keeper)
    events = AuditEvent.objects.count()
    result = load(keeper)
    assert result.added == [] and result.left_out == []
    assert result.added_messages() == [] and result.left_out_messages() == []
    assert AuditEvent.objects.count() == events
    assert Priority.objects.count() == 3


def test_an_existing_code_is_left_exactly_as_it_is(keeper):
    load(keeper)
    CaseType.objects.filter(code="SURG").update(name="Our surgical service", is_active=False)
    Priority.objects.filter(code="RUSH").update(position=5, name="Expedited")
    result = load(keeper)
    assert result.added == [] and result.left_out == []
    surg = CaseType.objects.get(code="SURG")
    assert surg.name == "Our surgical service" and surg.is_active is False
    assert Priority.objects.get(code="RUSH").name == "Expedited"


def test_a_retired_record_missing_from_the_laboratory_is_added_back_only_by_code(keeper):
    load(keeper)
    # A retired starter record keeps its code, so it is not added again under that code.
    Procedure.objects.filter(code="EXC").update(is_active=False)
    result = load(keeper)
    assert result.added == []
    assert Procedure.objects.filter(code="EXC", is_active=False).count() == 1


def test_a_name_clash_with_an_active_record_is_left_out_and_reported(keeper):
    other = Priority.objects.create(code="NORMAL", name="Routine", position=1)
    result = load(keeper)
    assert [(m, c) for m, c, _ in result.left_out] == [(Priority, "ROUTINE")]
    (message,) = result.left_out_messages()
    assert "ROUTINE" in message and "priority" in message.lower()
    assert not Priority.objects.filter(code="ROUTINE").exists()
    # the rest of the load went on, and the clash left no half-saved row or event
    assert Priority.objects.filter(code__in=["RUSH", "STAT"]).count() == 2
    assert Priority.objects.get(pk=other.pk).name == "Routine"
    assert len(result.added) == TOTAL - 1
    assert not AuditEvent.objects.filter(object_id__isnull=True).exists()
    assert not AuditEvent.objects.filter(
        object_type="catalog.priority", after__code="ROUTINE"
    ).exists()
    # No priority was marked by the starter, so the laboratory still has none marked.
    assert not Priority.objects.filter(is_default=True).exists()


def test_a_prefix_already_used_is_left_out_and_reported(keeper):
    CaseType.objects.create(code="OWN", name="Our surgical", kind="surgical", prefix="S")
    result = load(keeper)
    assert [(m, c) for m, c, _ in result.left_out] == [(CaseType, "SURG")]
    assert CaseType.objects.count() == 4  # OWN and the other three
    assert not CaseType.objects.filter(code="SURG").exists()


def test_a_list_already_marked_keeps_its_mark(keeper):
    own_unknown = SexValue.objects.create(code="X", name="Not stated", means_unknown=True)
    own_default = Priority.objects.create(code="NORMAL", name="Normal", is_default=True)
    result = load(keeper)
    assert result.left_out == []
    assert list(SexValue.objects.filter(means_unknown=True)) == [own_unknown]
    assert list(Priority.objects.filter(is_default=True)) == [own_default]
    unknown = SexValue.objects.get(code="U")
    assert unknown.means_unknown is False and unknown.is_active
    assert Priority.objects.get(code="ROUTINE").is_default is False
    (event,) = AuditEvent.objects.filter(object_type="catalog.sexvalue", object_id=str(unknown.pk))
    assert event.after["means_unknown"] is False


def test_the_starter_does_not_move_a_mark_on_a_later_run(keeper):
    load(keeper)
    Priority.objects.filter(code="ROUTINE").update(is_default=False)
    Priority.objects.filter(code="RUSH").update(is_default=True)
    load(keeper)
    assert list(Priority.objects.filter(is_default=True).values_list("code", flat=True)) == ["RUSH"]


def test_missing_starter_is_true_while_one_code_is_absent(keeper):
    load(keeper)
    assert not missing_starter()
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE catalog_fixative CASCADE")
    assert missing_starter()


def test_the_messages_the_setup_hook_returns(keeper):
    added, left_out = starter.load_for_setup(actor=keeper, reason="Setup")
    assert added == [f"Loaded {TOTAL} starter reference list records."]
    assert left_out == []
    assert starter.load_for_setup(actor=keeper, reason="Setup") == ([], [])


# setup_lab


def first_run(**extra):
    args = dict(
        lab_name="Example Reference Laboratory",
        username="owner",
        email="owner@example.invalid",
        password=PASSWORD,
    )
    return setup_lab(**{**args, **extra})


def test_setup_lab_loads_the_starter_on_a_fresh_lab():
    result = first_run()
    assert f"Loaded {TOTAL} starter reference list records." in result.messages
    assert not result.warnings
    for model, count in COUNTS.items():
        assert model.objects.count() == count
    events = created_events().filter(object_type__startswith="catalog.")
    assert events.count() == TOTAL
    assert {e.actor.username for e in events} == {"owner"}
    assert {e.reason for e in events} == {"setup_lab command"}


def test_a_second_setup_run_adds_no_starter_and_changes_nothing():
    first_run()
    events = AuditEvent.objects.count()
    result = first_run()
    assert not result.changed and not result.warnings
    assert not any("starter" in m for m in result.messages)
    assert AuditEvent.objects.count() == events


def test_setup_without_a_username_warns_when_the_starter_is_missing():
    first_run()
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE catalog_procedure CASCADE")
    result = setup_lab()
    assert any("starter reference lists were not loaded" in w for w in result.warnings)
    assert not Procedure.objects.exists()


def test_setup_with_a_username_adds_what_is_missing_and_keeps_the_rest():
    first_run()
    from django.db import connection

    CaseType.objects.filter(code="SURG").update(name="Renamed by the laboratory")
    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE catalog_procedure CASCADE")
    result = setup_lab(username="owner")
    assert Procedure.objects.count() == 5
    assert CaseType.objects.get(code="SURG").name == "Renamed by the laboratory"
    assert any("Loaded 5 starter" in m for m in result.messages)
    assert not result.warnings


def test_setup_reports_a_starter_record_it_left_out():
    first_run()
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE catalog_priority CASCADE")
    Priority.objects.create(code="NORMAL", name="Routine")
    result = setup_lab(username="owner")
    assert any("ROUTINE" in w for w in result.warnings)
    assert Priority.objects.filter(code__in=["RUSH", "STAT"]).count() == 2
