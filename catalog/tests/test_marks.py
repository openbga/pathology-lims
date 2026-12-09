"""The marked record of a list: the default priority and the sex value that means unknown."""

import threading

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connections, transaction

from accounts.models import User
from catalog.models import Priority, SexValue, Stain
from core.models import AuditEvent

from .kinds import PRIORITY, SEX_VALUE, STAIN

pytestmark = pytest.mark.django_db


def events(kind, obj=None):
    found = AuditEvent.objects.filter(object_type=kind.object_type)
    return found.filter(object_id=str(obj.pk)) if obj is not None else found


def message_dict(call):
    with pytest.raises(ValidationError) as caught:
        call()
    return caught.value.message_dict


# 5. The marks


MARKED = [
    pytest.param(PRIORITY, "is_default", id="priority"),
    pytest.param(SEX_VALUE, "means_unknown", id="sex_value"),
    pytest.param(STAIN, "is_default", id="stain"),
]


@pytest.fixture
def holder(request, priorities, sex_values, stains):
    """The record carrying the mark, by kind."""
    return {
        "priority": priorities["routine"],
        "sex_value": sex_values["unknown"],
        "stain": stains["he"],
    }


def marked(kind, mark):
    return list(kind.model.objects.filter(**{mark: True}))


@pytest.mark.parametrize("kind, mark", MARKED)
def test_creating_a_marked_record_moves_the_mark(kind, mark, keeper, holder):
    old = holder[kind.key]
    new = kind.make(keeper, reason="Take over", **{mark: True})
    assert marked(kind, mark) == [new]
    old.refresh_from_db()
    assert getattr(old, mark) is False and old.revision == 2
    (event,) = events(kind, old)
    assert event.action == f"{kind.action}.updated"
    assert event.before[mark] is True and event.after[mark] is False
    assert event.reason == "Take over" and event.actor == keeper
    (created,) = events(kind, new)
    assert created.action == f"{kind.action}.created" and created.after[mark] is True


@pytest.mark.parametrize("kind, mark", MARKED)
def test_the_moved_mark_has_a_reason_even_when_create_gave_none(kind, mark, keeper, holder):
    new = kind.make(keeper, reason="", **{mark: True})
    event = events(kind, holder[kind.key]).get()
    assert event.reason  # the holder's own event says why its mark went
    assert new.name in event.reason


@pytest.mark.parametrize("kind, mark", MARKED)
def test_updating_a_record_to_carry_the_mark_moves_it(kind, mark, keeper, holder, existing):
    old, new = holder[kind.key], existing[kind.key]
    changed = kind.change(keeper, new, reason="Now the one", **{mark: True})
    assert getattr(changed, mark) is True and changed.revision == 2
    assert marked(kind, mark) == [changed]
    old.refresh_from_db()
    assert getattr(old, mark) is False and old.revision == 2
    (event,) = events(kind, old)
    assert event.action == f"{kind.action}.updated" and event.reason == "Now the one"
    assert event.before[mark] is True and event.after[mark] is False
    (own,) = events(kind, new)
    assert own.before[mark] is False and own.after[mark] is True


@pytest.mark.parametrize("kind, mark", MARKED)
def test_the_mark_can_move_back_and_forth(kind, mark, keeper, holder, existing):
    old, new = holder[kind.key], existing[kind.key]
    new = kind.change(keeper, new, **{mark: True})
    old.refresh_from_db()
    kind.change(keeper, old, **{mark: True})
    assert marked(kind, mark) == [old.__class__.objects.get(pk=old.pk)]


@pytest.mark.parametrize("kind, mark", MARKED)
def test_clearing_the_mark_on_the_holder_is_refused(kind, mark, keeper, holder):
    record = holder[kind.key]
    errors = message_dict(lambda: kind.change(keeper, record, **{mark: False}))
    assert mark in errors
    record.refresh_from_db()
    assert getattr(record, mark) is True and record.revision == 1
    assert not events(kind).exists()


@pytest.mark.parametrize("kind, mark", MARKED)
def test_retiring_the_holder_is_refused(kind, mark, keeper, holder):
    record = holder[kind.key]
    errors = message_dict(lambda: kind.change(keeper, record, is_active=False))
    assert "is_active" in errors
    record.refresh_from_db()
    assert record.is_active is True and record.revision == 1
    assert not events(kind).exists()


@pytest.mark.parametrize("kind, mark", MARKED)
def test_a_retired_record_cannot_be_given_the_mark(kind, mark, keeper, holder, existing):
    record = kind.change(keeper, existing[kind.key], is_active=False)
    errors = message_dict(lambda: kind.change(keeper, record, **{mark: True}))
    assert mark in errors and "retired" in errors[mark][0]
    assert marked(kind, mark) == [holder[kind.key]]


@pytest.mark.parametrize("kind, mark", MARKED)
def test_a_new_record_cannot_be_marked_and_stay_retired(kind, mark, keeper, holder):
    # create has no is_active argument: a new record is active, so the mark is simply moved
    assert kind.make(keeper, **{mark: True}).is_active


@pytest.mark.parametrize("kind, mark", MARKED)
def test_the_first_marked_record_is_created_when_none_exists(kind, mark, keeper):
    obj = kind.make(keeper, **{mark: True})
    assert marked(kind, mark) == [obj]
    assert events(kind).count() == 1


@pytest.mark.parametrize("kind, mark", MARKED)
def test_the_mark_can_be_given_to_an_unmarked_list_by_update(kind, mark, keeper):
    first = kind.make(keeper, code="FIRST", name="First")
    second = kind.make(keeper, code="SECOND", name="Second")
    assert marked(kind, mark) == []
    kind.change(keeper, second, **{mark: True})
    assert marked(kind, mark) == [second]
    first.refresh_from_db()
    assert first.revision == 1


@pytest.mark.parametrize("kind, mark", MARKED)
def test_other_changes_to_the_holder_keep_the_mark(kind, mark, keeper, holder):
    record = holder[kind.key]
    changed = kind.change(keeper, record, name="Renamed holder")
    assert getattr(changed, mark) is True
    assert marked(kind, mark) == [changed]


@pytest.mark.parametrize("kind, mark", MARKED)
def test_the_database_refuses_a_marked_inactive_row(kind, mark, holder, existing):
    with pytest.raises(IntegrityError), transaction.atomic():
        kind.model.objects.filter(pk=holder[kind.key].pk).update(is_active=False)
    with pytest.raises(IntegrityError), transaction.atomic():
        kind.model.objects.filter(pk=existing[kind.key].pk).update(
            **{mark: True, "is_active": False}
        )


@pytest.mark.parametrize("kind, mark", MARKED)
def test_the_database_refuses_a_second_marked_row(kind, mark, holder, existing):
    with pytest.raises(IntegrityError), transaction.atomic():
        kind.model.objects.filter(pk=existing[kind.key].pk).update(**{mark: True})
    assert marked(kind, mark) == [holder[kind.key]]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "kind, mark, model",
    [
        (PRIORITY, "is_default", Priority),
        (SEX_VALUE, "means_unknown", SexValue),
        (STAIN, "is_default", Stain),
    ],
)
def test_two_changes_marking_different_records_at_once_leave_one_mark(kind, mark, model, make_user):
    actor_a, actor_b = make_user("racer-a", "supervisor"), make_user("racer-b", "supervisor")
    first = kind.make(actor_a, code="FIRST", name="First", **{mark: True})
    second = kind.make(actor_a, code="SECOND", name="Second")
    third = kind.make(actor_a, code="THIRD", name="Third")
    barrier = threading.Barrier(2)
    outcomes = {}

    def run(actor, record):
        try:
            barrier.wait(timeout=10)
            kind.change(User.objects.get(pk=actor.pk), record, reason="Race", **{mark: True})
            outcomes[record.pk] = "saved"
        except ValidationError:
            outcomes[record.pk] = "refused"
        except Exception as error:  # a deadlock or an IntegrityError is the failure under test
            outcomes[record.pk] = repr(error)
        finally:
            connections.close_all()

    threads = [
        threading.Thread(target=run, args=(actor_a, second)),
        threading.Thread(target=run, args=(actor_b, third)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert set(outcomes.values()) <= {"saved", "refused"}, outcomes
    assert len(outcomes) == 2
    holders = list(model.objects.filter(**{mark: True}))
    assert len(holders) == 1
    assert holders[0].pk in (second.pk, third.pk)
    assert model.objects.get(pk=first.pk).__dict__[mark] is False
    assert "saved" in outcomes.values()
