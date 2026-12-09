"""Changes to the reference lists: who may make them, what they record, what they refuse."""

import pytest
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import PermissionDenied, ValidationError

from catalog import services
from catalog.models import CaseType
from catalog.usage import _PREFIX_USES, register_prefix_use
from core.models import AuditEvent

from .conftest import KEEPERS, READ_ONLY
from .kinds import ALL, CASE_TYPE, IDS, PRIORITY, SEX_VALUE

pytestmark = pytest.mark.django_db
everything = pytest.mark.parametrize("kind", ALL, ids=IDS)


def events(kind, obj=None):
    found = AuditEvent.objects.filter(object_type=kind.object_type)
    return found.filter(object_id=str(obj.pk)) if obj is not None else found


def message_dict(call):
    with pytest.raises(ValidationError) as caught:
        call()
    return caught.value.message_dict


# 1. Authorization


@everything
@pytest.mark.parametrize("role", KEEPERS)
def test_supervisor_and_admin_create_and_update(kind, role, make_user, existing):
    actor = make_user(f"actor-{role}", role)
    created = kind.make(actor)
    assert created.pk and created.revision == 1
    changed = kind.change(actor, existing[kind.key], name="Renamed record")
    assert changed.name == "Renamed record" and changed.revision == 2


@everything
def test_every_other_account_is_refused_by_the_services(
    kind, make_user, portal_user, existing, keeper
):
    record = existing[kind.key]
    owner = make_user("owner", is_staff=True, is_superuser=True)  # no lab role: no access
    refused = [make_user(f"actor-{r}", r) for r in READ_ONLY]
    refused += [owner, portal_user, AnonymousUser()]
    before = (kind.model.objects.count(), record.name, record.revision)
    for actor in refused:
        with pytest.raises(PermissionDenied):
            kind.make(
                actor,
                code="REFUSED",
                name="Refused",
                **({"prefix": "Z"} if kind is CASE_TYPE else {}),
            )
        with pytest.raises(PermissionDenied):
            kind.change(actor, record, name="Refused")
    record.refresh_from_db()
    assert (kind.model.objects.count(), record.name, record.revision) == before
    assert not events(kind).exists()


def test_a_refused_actor_is_refused_before_the_reason_is_checked(reader, surgical):
    with pytest.raises(PermissionDenied):
        CASE_TYPE.change(reader, surgical, reason="", name="X")


@everything
def test_an_inactive_supervisor_is_refused(kind, make_user, existing):
    actor = make_user("gone", "supervisor", is_active=False)
    with pytest.raises(PermissionDenied):
        kind.change(actor, existing[kind.key], name="Refused")


@everything
def test_a_role_removed_between_the_form_and_the_save_refuses_the_change(kind, make_user, existing):
    actor = make_user("moved", "supervisor")
    drawn = type(actor).objects.get(pk=actor.pk)  # the account as the page held it
    actor.groups.remove(Group.objects.get(name="supervisor"))
    record = existing[kind.key]
    with pytest.raises(PermissionDenied):
        kind.change(drawn, record, name="Too late")
    with pytest.raises(PermissionDenied):
        kind.make(drawn, code="LATE", **({"prefix": "L"} if kind is CASE_TYPE else {}))
    record.refresh_from_db()
    assert record.name != "Too late" and record.revision == 1
    assert not events(kind).exists()


# 2. Audit


@everything
def test_create_records_the_snapshot_and_the_reason(kind, keeper):
    obj = kind.make(keeper, code="NEWONE", name="New record", reason="Needed for the new bench")
    (event,) = events(kind, obj)
    assert event.action == f"{kind.action}.created"
    assert event.actor == keeper
    assert event.reason == "Needed for the new bench"
    assert event.before == {}
    assert event.after["code"] == "NEWONE" and event.after["name"] == "New record"
    assert event.after["is_active"] is True


@everything
def test_update_records_before_after_and_the_reason(kind, keeper, existing):
    record = existing[kind.key]
    old_name = record.name
    kind.change(keeper, record, reason="Spelling fixed", name="Better name")
    (event,) = events(kind, record)
    assert event.action == f"{kind.action}.updated"
    assert event.actor == keeper and event.reason == "Spelling fixed"
    assert event.before["name"] == old_name and event.after["name"] == "Better name"
    assert event.before["code"] == event.after["code"] == record.code


@everything
@pytest.mark.parametrize("reason", ["", "   ", None])
def test_an_update_needs_a_reason(kind, keeper, existing, reason):
    record = existing[kind.key]
    errors = message_dict(lambda: kind.change(keeper, record, reason=reason, name="Other"))
    assert "reason" in errors
    record.refresh_from_db()
    assert record.revision == 1 and not events(kind).exists()


@everything
def test_a_save_that_changes_nothing_is_refused(kind, keeper, existing):
    record = existing[kind.key]
    with pytest.raises(ValidationError, match=services.NO_CHANGE):
        kind.change(keeper, record, name=record.name)
    with pytest.raises(ValidationError, match=services.NO_CHANGE):
        kind.change(keeper, record, name=f"  {record.name}  ")  # spaces are not a change
    record.refresh_from_db()
    assert record.revision == 1 and not events(kind).exists()


@everything
def test_a_stale_revision_is_refused_and_nothing_is_written(kind, keeper, existing):
    record = existing[kind.key]
    kind.change(keeper, record, name="First change")
    with pytest.raises(ValidationError, match=services.CHANGED[kind.model]):
        kind.change(keeper, record, revision=1, name="Second change")
    record.refresh_from_db()
    assert record.name == "First change" and record.revision == 2
    assert events(kind, record).count() == 1


@everything
def test_a_missing_record_is_answered_as_changed(kind, keeper, existing):
    record = existing[kind.key]
    pk = record.pk + 1000
    with pytest.raises(ValidationError, match=services.CHANGED[kind.model]):
        kind.update(actor=keeper, **{kind.id_kw: pk}, expected_revision=1, reason="x", name="Nope")


@everything
def test_the_code_is_saved_in_capitals_without_spaces(kind, keeper):
    obj = kind.make(keeper, code="  mixed-code_1 ")
    assert obj.code == "MIXED-CODE_1"
    obj.refresh_from_db()
    assert obj.code == "MIXED-CODE_1"
    assert events(kind, obj).get().after["code"] == "MIXED-CODE_1"


@everything
@pytest.mark.parametrize("code", ["", "-LEADING", "has space", "bad!", "a" * 21])
def test_a_malformed_code_is_refused(kind, keeper, code):
    errors = message_dict(lambda: kind.make(keeper, code=code))
    assert "code" in errors
    assert not kind.model.objects.exists()


@everything
def test_a_code_cannot_be_reused(kind, keeper, existing):
    record = existing[kind.key]
    extra = {"prefix": "Z"} if kind is CASE_TYPE else {}
    errors = message_dict(
        lambda: kind.make(keeper, code=record.code.lower(), name="Another name", **extra)
    )
    assert "code" in errors


@everything
def test_a_code_change_is_refused(kind, keeper, existing):
    record = existing[kind.key]
    errors = message_dict(lambda: kind.change(keeper, record, code="OTHER", name="Renamed"))
    assert errors["code"] == [services.CODE_FIXED]
    record.refresh_from_db()
    assert record.revision == 1 and not events(kind).exists()


@everything
def test_giving_the_same_code_again_is_not_a_change_of_code(kind, keeper, existing):
    record = existing[kind.key]
    changed = kind.change(keeper, record, code=record.code.lower(), name="Renamed")
    assert changed.name == "Renamed" and changed.code == record.code


@everything
def test_retiring_and_reactivating_are_audited_changes(kind, keeper, existing):
    record = existing[kind.key]
    retired = kind.change(keeper, record, reason="Not used", is_active=False)
    assert retired.is_active is False
    back = kind.change(keeper, retired, reason="Used again", is_active=True)
    assert back.is_active is True and back.revision == 3
    first, second = events(kind, record).order_by("occurred_at")
    assert (first.before["is_active"], first.after["is_active"]) == (True, False)
    assert (second.before["is_active"], second.after["is_active"]) == (False, True)


@everything
@pytest.mark.parametrize("value", ["yes", "true", 1, 0, None, "on"])
def test_is_active_must_be_a_real_boolean(kind, keeper, existing, value):
    record = existing[kind.key]
    errors = message_dict(lambda: kind.change(keeper, record, is_active=value))
    assert "is_active" in errors
    record.refresh_from_db()
    assert record.is_active is True and record.revision == 1


@pytest.mark.parametrize("kind", [PRIORITY, SEX_VALUE], ids=["priority", "sex_value"])
@pytest.mark.parametrize("value", ["3", 3.5, True, False, None])
def test_position_must_be_a_whole_number_on_update(kind, keeper, existing, value):
    record = existing[kind.key]
    errors = message_dict(lambda: kind.change(keeper, record, position=value))
    assert "position" in errors
    record.refresh_from_db()
    assert record.revision == 1


@pytest.mark.parametrize("kind", [PRIORITY, SEX_VALUE], ids=["priority", "sex_value"])
@pytest.mark.parametrize("value", ["3", True, 2.0])
def test_position_must_be_a_whole_number_on_create(kind, keeper, value):
    errors = message_dict(lambda: kind.make(keeper, position=value))
    assert "position" in errors
    assert not kind.model.objects.exists()


@pytest.mark.parametrize("kind", [PRIORITY, SEX_VALUE], ids=["priority", "sex_value"])
@pytest.mark.parametrize("value", [-1, 1000, 70000])
def test_position_out_of_range_is_refused(kind, keeper, existing, value):
    record = existing[kind.key]
    errors = message_dict(lambda: kind.change(keeper, record, position=value))
    assert "position" in errors


def test_the_mark_flags_must_be_real_booleans_on_create(keeper):
    assert "is_default" in message_dict(lambda: PRIORITY.make(keeper, is_default="yes"))
    assert "means_unknown" in message_dict(lambda: SEX_VALUE.make(keeper, means_unknown="yes"))


@everything
def test_an_unknown_field_is_a_programming_error(kind, keeper, existing):
    with pytest.raises(TypeError):
        kind.change(keeper, existing[kind.key], colour="red")


@everything
def test_a_name_is_required_and_saved_without_surrounding_spaces(kind, keeper):
    assert "name" in message_dict(lambda: kind.make(keeper, name="   "))
    obj = kind.make(keeper, name="  Padded name  ")
    assert obj.name == "Padded name"


# 3. Case types


@pytest.mark.parametrize("prefix", ["s", " ab ", "Xyz", "q"])
def test_a_prefix_is_saved_in_capitals(keeper, prefix):
    obj = CASE_TYPE.make(keeper, prefix=prefix)
    assert obj.prefix == prefix.strip().upper()
    assert events(CASE_TYPE, obj).get().after["prefix"] == prefix.strip().upper()


@pytest.mark.parametrize("prefix", ["", "S1", "1", "ABCD", "A-B", "A B", "É"])
def test_a_prefix_is_one_to_three_letters_only(keeper, prefix):
    errors = message_dict(lambda: CASE_TYPE.make(keeper, prefix=prefix))
    assert "prefix" in errors
    assert not CaseType.objects.exists()


def test_a_prefix_is_unique_among_all_case_types_retired_ones_included(keeper, surgical):
    errors = message_dict(lambda: CASE_TYPE.make(keeper, code="SECOND", prefix="s"))
    assert errors["prefix"] == ["Another case type already uses this prefix."]
    CASE_TYPE.change(keeper, surgical, is_active=False)
    errors = message_dict(lambda: CASE_TYPE.make(keeper, code="THIRD", prefix="S"))
    assert errors["prefix"] == ["Another case type already uses this prefix."]
    assert CaseType.objects.count() == 1


def test_a_prefix_taken_by_another_case_type_cannot_be_changed_to(keeper, surgical):
    other = CASE_TYPE.make(keeper, code="OTHER", name="Other", prefix="O")
    errors = message_dict(lambda: CASE_TYPE.change(keeper, other, prefix="s"))
    assert errors["prefix"] == ["Another case type already uses this prefix."]
    other.refresh_from_db()
    assert other.prefix == "O" and other.revision == 1


@pytest.mark.parametrize("kind", ["", "other", "SURGICAL", "gyn-cytology"])
def test_a_kind_must_be_one_of_the_case_kinds(keeper, kind):
    errors = message_dict(lambda: CASE_TYPE.make(keeper, kind=kind))
    assert "kind" in errors
    assert not CaseType.objects.exists()


def test_a_kind_change_to_a_valid_kind_is_saved_and_an_invalid_one_refused(keeper, surgical):
    changed = CASE_TYPE.change(keeper, surgical, kind="consultation")
    assert changed.kind == "consultation"
    assert "kind" in message_dict(lambda: CASE_TYPE.change(keeper, changed, kind="nonsense"))


@pytest.fixture
def prefix_use():
    """Register a check, as an app numbering cases would, and remove it afterwards."""
    state = {"used": False}

    def check(case_type_id):
        state["checked"] = case_type_id
        return state["used"]

    register_prefix_use(check)
    yield state
    _PREFIX_USES.remove(check)


def test_the_prefix_changes_while_nothing_uses_it(keeper, surgical, prefix_use):
    changed = CASE_TYPE.change(keeper, surgical, prefix="x")
    assert changed.prefix == "X"
    assert prefix_use["checked"] == surgical.pk
    (event,) = events(CASE_TYPE, surgical)
    assert (event.before["prefix"], event.after["prefix"]) == ("S", "X")


def test_the_prefix_changes_when_no_check_is_registered(keeper, surgical):
    assert CASE_TYPE.change(keeper, surgical, prefix="x").prefix == "X"


def test_the_prefix_is_fixed_once_a_registered_check_finds_it_in_use(keeper, surgical, prefix_use):
    prefix_use["used"] = True
    errors = message_dict(lambda: CASE_TYPE.change(keeper, surgical, prefix="x"))
    assert errors["prefix"] == [services.PREFIX_FIXED]
    surgical.refresh_from_db()
    assert surgical.prefix == "S" and surgical.revision == 1
    assert not events(CASE_TYPE).exists()


def test_other_details_still_change_when_the_prefix_is_in_use(keeper, surgical, prefix_use):
    prefix_use["used"] = True
    changed = CASE_TYPE.change(keeper, surgical, name="Surgical (main)", prefix="s")
    assert changed.name == "Surgical (main)" and changed.prefix == "S"


def test_a_registered_check_is_only_asked_for_a_prefix_change(keeper, surgical, prefix_use):
    prefix_use["used"] = True
    CASE_TYPE.change(keeper, surgical, is_active=False)
    assert "checked" not in prefix_use


# 4. Names are unique among active records, ignoring case


@everything
def test_an_active_name_is_unique_ignoring_case(kind, keeper, existing):
    record = existing[kind.key]
    extra = {"prefix": "Z"} if kind is CASE_TYPE else {}
    with pytest.raises(ValidationError):
        kind.make(keeper, code="CLASH", name=record.name.upper(), **extra)
    assert kind.model.objects.count() == kind.model.objects.exclude(code="CLASH").count()
    other = kind.make(keeper, code="OTHERNAME", name="Another one", **extra)
    with pytest.raises(ValidationError):
        kind.change(keeper, other, name=record.name.lower())
    other.refresh_from_db()
    assert other.name == "Another one" and other.revision == 1


@everything
def test_a_retired_name_can_be_reused_and_not_reactivated_while_taken(kind, keeper, existing):
    record = existing[kind.key]
    extra = {"prefix": "Z"} if kind is CASE_TYPE else {}
    retired = kind.change(keeper, record, reason="Retire", is_active=False)
    reused = kind.make(keeper, code="REUSE", name=record.name.upper(), **extra)
    assert reused.is_active and reused.name == record.name.upper()
    with pytest.raises(ValidationError):
        kind.change(keeper, retired, reason="Back", is_active=True)
    retired.refresh_from_db()
    assert retired.is_active is False
    # Once the new record is retired too, the old one may come back.
    kind.change(keeper, reused, reason="Retire", is_active=False)
    assert kind.change(keeper, retired, reason="Back", is_active=True).is_active


@everything
def test_two_retired_records_may_share_a_name(kind, keeper, existing):
    record = existing[kind.key]
    extra = {"prefix": "Z"} if kind is CASE_TYPE else {}
    kind.change(keeper, record, is_active=False)
    second = kind.make(keeper, code="SECOND", name=record.name, **extra)
    kind.change(keeper, second, is_active=False)
    assert kind.model.objects.filter(name=record.name, is_active=False).count() == 2


@everything
def test_a_reason_must_be_text(kind, keeper, existing):
    record = existing[kind.key]
    assert "reason" in message_dict(lambda: kind.change(keeper, record, reason=5, name="Other"))
    assert "reason" in message_dict(lambda: kind.make(keeper, reason=5))
    record.refresh_from_db()
    assert record.revision == 1
