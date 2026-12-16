"""Code system changes: who may make them, what a load does to the concepts, what is recorded, and
what is refused."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection

from codes.models import ChangeKind, CodeSystem, Concept, ConceptChange, ConceptLoad
from codes.services import (
    CHANGED,
    NO_CHANGE,
    RETIRED,
    create_code_system,
    load_concepts,
    update_code_system,
)
from core.models import AuditEvent

from .conftest import READ_ONLY, V1, read

pytestmark = pytest.mark.django_db(transaction=False)


def concepts(system):
    return {c.code: (c.display, c.is_active) for c in Concept.objects.filter(system=system)}


def load(actor, system, text, version, **extra):
    system.refresh_from_db()
    return load_concepts(
        actor=actor,
        system_id=system.pk,
        expected_revision=system.revision,
        version=version,
        read=read(text, name=f"{version}.csv"),
        **extra,
    )


def test_create_records_the_code_system_and_an_audit_event(keeper, system):
    assert system.revision == 1 and system.version == "" and system.is_active
    event = AuditEvent.objects.get(object_type="codes.codesystem", object_id=str(system.pk))
    assert event.action == "codesystem.created" and event.actor == keeper
    assert event.after["address"] == "https://codes.example.invalid/sites"


@pytest.mark.parametrize("role", READ_ONLY)
def test_other_roles_cannot_create_update_or_load(make_user, role, loaded):
    actor = make_user(f"r-{role}", role)
    with pytest.raises(PermissionDenied):
        create_code_system(actor=actor, name="X", address="urn:x:1", licence_note="n")
    with pytest.raises(PermissionDenied):
        update_code_system(
            actor=actor,
            system_id=loaded.pk,
            expected_revision=loaded.revision,
            reason="r",
            name="Y",
        )
    with pytest.raises(PermissionDenied):
        load(actor, loaded, V1, "v9")
    assert ConceptLoad.objects.count() == 1


def test_admin_keeps_code_systems(make_user):
    admin = make_user("adm", "admin")
    system = create_code_system(
        actor=admin, name="Admin codes", address="urn:oid:1.2.3", licence_note="None needed."
    )
    assert load(admin, system, V1, "1").added == 3


def test_a_role_taken_away_while_waiting_refuses_the_change(keeper, system):
    keeper.groups.remove(Group.objects.get(name="supervisor"))
    with pytest.raises(PermissionDenied):
        update_code_system(
            actor=keeper, system_id=system.pk, expected_revision=1, reason="r", name="New"
        )


def test_first_load_adds_every_concept_and_records_who_and_what(keeper, loaded):
    assert loaded.version == "v1" and loaded.revision == 2
    assert concepts(loaded) == {
        "X-1": ("Invented site one", True),
        "X-2": ("Invented site two", True),
        "X-3": ("Invented site three", True),
    }
    first = ConceptLoad.objects.get(system=loaded)
    assert (first.sequence, first.version, first.rows, first.added) == (1, "v1", 3, 3)
    assert first.loaded_by == keeper and first.file_name == "concepts.csv"
    assert len(first.file_sha256) == 64
    assert ConceptChange.objects.filter(load=first, kind=ChangeKind.ADDED).count() == 3
    event = AuditEvent.objects.get(action="codesystem.loaded", object_id=str(loaded.pk))
    assert event.before["version"] == "" and event.after["version"] == "v1"
    assert event.after["added"] == 3 and event.after["file_sha256"] == first.file_sha256


def test_a_later_load_changes_retires_restores_and_adds(keeper, loaded):
    second = load(
        keeper,
        loaded,
        "code,display\nX-1,Invented site one\nX-2,Site two renamed\nX-4,New\n",
        "v2",
        reason="Annual update",
    )
    assert (second.sequence, second.added, second.changed, second.retired, second.restored) == (
        2,
        1,
        1,
        1,
        0,
    )
    assert second.reason == "Annual update"
    assert concepts(loaded) == {
        "X-1": ("Invented site one", True),
        "X-2": ("Site two renamed", True),
        "X-3": ("Invented site three", False),
        "X-4": ("New", True),
    }
    changed = ConceptChange.objects.get(load=second, kind=ChangeKind.CHANGED)
    assert (changed.display_before, changed.display_after) == (
        "Invented site two",
        "Site two renamed",
    )
    retired = ConceptChange.objects.get(load=second, kind=ChangeKind.RETIRED)
    assert retired.concept.code == "X-3" and retired.display_after == "Invented site three"
    # An unchanged concept keeps the load that last changed it.
    assert Concept.objects.get(system=loaded, code="X-1").load.sequence == 1

    third = load(keeper, loaded, "code,display\nX-3,Back again\n", "v3")
    assert (third.restored, third.retired) == (1, 3)
    assert concepts(loaded)["X-3"] == ("Back again", True)
    restored = ConceptChange.objects.get(load=third, kind=ChangeKind.RESTORED)
    assert restored.display_before == "Invented site three"
    loaded.refresh_from_db()
    assert loaded.version == "v3"


def test_a_new_version_that_changes_no_concept_is_recorded(keeper, loaded):
    again = load(keeper, loaded, V1, "v1.1")
    assert (again.added, again.changed, again.retired, again.restored) == (0, 0, 0, 0)
    loaded.refresh_from_db()
    assert loaded.version == "v1.1"


def test_the_same_concepts_under_the_same_version_are_refused(keeper, loaded):
    with pytest.raises(ValidationError) as caught:
        load(keeper, loaded, V1, "v1")
    assert "Nothing was loaded" in caught.value.messages[0]
    assert ConceptLoad.objects.filter(system=loaded).count() == 1


def test_a_stale_revision_refuses_the_load_and_writes_nothing(keeper, loaded):
    with pytest.raises(ValidationError) as caught:
        load_concepts(
            actor=keeper,
            system_id=loaded.pk,
            expected_revision=1,
            version="v2",
            read=read("code,display\nZ,z\n"),
        )
    assert caught.value.messages == [CHANGED]
    assert ConceptLoad.objects.count() == 1 and not Concept.objects.filter(code="Z").exists()


def test_a_retired_code_system_takes_no_load(keeper, loaded):
    update_code_system(
        actor=keeper,
        system_id=loaded.pk,
        expected_revision=loaded.revision,
        reason="No longer used",
        is_active=False,
    )
    with pytest.raises(ValidationError) as caught:
        load(keeper, loaded, "code,display\nZ,z\n", "v2")
    assert caught.value.messages == [RETIRED]


@pytest.mark.parametrize("version", ["", "   ", "v" * 61])
def test_a_version_is_required_and_bounded(keeper, loaded, version):
    with pytest.raises(ValidationError) as caught:
        load(keeper, loaded, "code,display\nZ,z\n", version)
    assert "version" in caught.value.message_dict


def test_update_needs_a_reason_and_a_change_and_audits_before_and_after(keeper, system):
    with pytest.raises(ValidationError) as caught:
        update_code_system(
            actor=keeper, system_id=system.pk, expected_revision=1, reason=" ", name="Renamed"
        )
    assert "reason" in caught.value.message_dict
    with pytest.raises(ValidationError) as caught:
        update_code_system(
            actor=keeper,
            system_id=system.pk,
            expected_revision=1,
            reason="r",
            name=" Invented site codes ",
        )
    assert caught.value.messages == [NO_CHANGE]
    update_code_system(
        actor=keeper, system_id=system.pk, expected_revision=1, reason="Typo", name="Invented sites"
    )
    event = AuditEvent.objects.get(action="codesystem.updated")
    assert event.before["name"] == "Invented site codes" and event.after["name"] == "Invented sites"
    assert event.reason == "Typo"
    with pytest.raises(ValidationError) as caught:
        update_code_system(
            actor=keeper, system_id=system.pk, expected_revision=1, reason="r", name="Again"
        )
    assert caught.value.messages == [CHANGED]


def test_addresses_are_unique_and_names_unique_among_active(keeper, system):
    with pytest.raises(ValidationError) as caught:
        create_code_system(actor=keeper, name="Other", address=system.address, licence_note="n")
    assert "address" in caught.value.message_dict
    with pytest.raises(ValidationError):
        create_code_system(
            actor=keeper, name="invented SITE codes", address="urn:x:2", licence_note="n"
        )
    update_code_system(
        actor=keeper, system_id=system.pk, expected_revision=1, reason="Old", is_active=False
    )
    assert create_code_system(
        actor=keeper, name="Invented site codes", address="urn:x:2", licence_note="n"
    ).is_active


@pytest.mark.parametrize("address", ["no scheme", "https://with space/x", "", "1http://x"])
def test_an_address_without_a_scheme_or_with_spaces_is_refused(keeper, address):
    with pytest.raises(ValidationError) as caught:
        create_code_system(actor=keeper, name="X", address=address, licence_note="n")
    assert "address" in caught.value.message_dict


def test_text_arguments_are_typed_at_the_boundary(keeper, system):
    with pytest.raises(ValidationError):
        create_code_system(actor=keeper, name=None, address="urn:x:3", licence_note="n")
    with pytest.raises(ValidationError):
        create_code_system(actor=keeper, name="A\x00", address="urn:x:3", licence_note="n")
    with pytest.raises(ValidationError):
        update_code_system(
            actor=keeper, system_id=system.pk, expected_revision=1, reason="r", is_active="no"
        )
    with pytest.raises(TypeError):
        update_code_system(
            actor=keeper, system_id=system.pk, expected_revision=1, reason="r", version="v9"
        )
    with pytest.raises(ValidationError):
        update_code_system(actor=keeper, system_id="1", expected_revision=1, reason="r", name="Q")


def test_large_load_stays_within_a_bounded_number_of_queries(
    keeper, system, django_assert_max_num_queries
):
    text = "code,display\n" + "".join(f"C{i},Invented {i}\n" for i in range(5000))
    parsed = read(text)
    with django_assert_max_num_queries(40):
        load_concepts(
            actor=keeper, system_id=system.pk, expected_revision=1, version="big", read=parsed
        )
    assert Concept.objects.filter(system=system).count() == 5000


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM codes_codesystem",
        "DELETE FROM codes_concept",
        "UPDATE codes_concept SET code = 'Z'",
        "UPDATE codes_concept SET system_id = system_id + 1",
        "UPDATE codes_conceptload SET version = 'changed'",
        "DELETE FROM codes_conceptload",
        "UPDATE codes_conceptchange SET display_after = 'changed'",
        "DELETE FROM codes_conceptchange",
    ],
)
def test_the_database_keeps_code_systems_concepts_loads_and_changes(loaded, sql):
    from django.db import DatabaseError, transaction

    with pytest.raises(DatabaseError, match="never|retired"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(sql)
    assert CodeSystem.objects.filter(pk=loaded.pk).exists()
    assert Concept.objects.filter(system=loaded).count() == 3


@pytest.mark.parametrize(
    "concepts",
    [{}, {"A": ""}, {"": "x"}, {"A": "x" * 501}, {"A": 5}, {"A\x00": "x"}],
)
def test_a_load_built_by_a_caller_is_checked(keeper, system, concepts):
    from codes.loading import ReadFile

    bad = ReadFile(name="x.csv", sha256="0" * 64, concepts=concepts)
    with pytest.raises(ValidationError):
        load_concepts(actor=keeper, system_id=system.pk, expected_revision=1, version="1", read=bad)
    with pytest.raises(ValidationError):
        load_concepts(
            actor=keeper,
            system_id=system.pk,
            expected_revision=1,
            version="1",
            read=ReadFile(name="x.csv", sha256="nothex", concepts={"A": "x"}),
        )
    with pytest.raises(ValidationError):
        load_concepts(
            actor=keeper,
            system_id=system.pk,
            expected_revision=1,
            version="1",
            read=read("code,display\nA,x\n"),
            reason="n" * 2001,
        )
    assert not ConceptLoad.objects.exists()


def test_changing_many_concepts_keeps_a_bounded_number_of_queries(
    keeper, system, django_assert_max_num_queries
):
    first = "code,display\n" + "".join(f"C{i},Invented {i}\n" for i in range(3000))
    load(keeper, system, first, "1")
    second = "code,display\n" + "".join(f"C{i},Renamed {i}\n" for i in range(1, 3001))
    parsed = read(second)
    system.refresh_from_db()
    with django_assert_max_num_queries(40):
        result = load_concepts(
            actor=keeper,
            system_id=system.pk,
            expected_revision=system.revision,
            version="2",
            read=parsed,
        )
    assert (result.added, result.changed, result.retired) == (1, 2999, 1)
    renamed = Concept.objects.get(system=system, code="C5")
    assert renamed.display == "Renamed 5" and renamed.load == result and renamed.is_active
    gone = Concept.objects.get(system=system, code="C0")
    assert not gone.is_active and gone.load == result and gone.display == "Invented 0"
