"""Fixes of the independent review of 2026-12-09 (C1 to C3), with the neighbouring cases: the
demonstration seed when its account may no longer keep the lists, setup_lab's starter when the
laboratory's lists refuse a starter record, and the record's id and revision at the update
services' boundary. Synthetic data only."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection

from accounts.models import User
from accounts.setup import setup_lab
from catalog.models import CaseType, Fixative, Priority, Procedure, SexValue
from catalog.starter import load_starter, missing_starter
from core.models import AuditEvent

from .conftest import PASSWORD
from .kinds import ALL, IDS

pytestmark = pytest.mark.django_db
everything = pytest.mark.parametrize("kind", ALL, ids=IDS)
LISTS = (CaseType, Procedure, Fixative, Priority, SexValue)
SHARED = "synthetic-test-password-only"


def first_run(**extra):
    args = dict(
        lab_name="Example Reference Laboratory",
        username="owner",
        email="owner@example.invalid",
        password=PASSWORD,
    )
    return setup_lab(**{**args, **extra})


def starter_warning(result):
    return [w for w in result.warnings if "starter reference lists were not loaded" in w]


# C1: the seed leaves out what its account may no longer add, and keeps the rest.


@pytest.fixture
def seeded_without_lists(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    with connection.cursor() as cursor:
        # The demonstration's records that name the lists (patients, and later cases) go with
        # them (CASCADE, on this disposable test database), once their deferred checks have run
        # (TRUNCATE refuses while any is pending).
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(
            "TRUNCATE catalog_casetype, catalog_procedure, catalog_fixative, catalog_priority, "
            "catalog_sexvalue CASCADE"
        )
        # Reseed under the same rules as a fresh transaction. A snippet and its
        # first revision, for example, are written in two statements.
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
    yield User.objects.get(username="demo_supervisor")
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


@pytest.mark.parametrize("edit", ["role_removed", "deactivated"])
def test_the_seed_leaves_out_what_its_account_may_no_longer_add(seeded_without_lists, edit):
    supervisor = seeded_without_lists
    if edit == "role_removed":
        supervisor.groups.remove(Group.objects.get(name="supervisor"))
    else:
        supervisor.is_active = False
        supervisor.save()
    call_command("seed_demo", verbosity=0)
    # The starter stands alone: it checks no role.
    assert CaseType.objects.filter(code="SURG").exists()
    assert Priority.objects.get(is_default=True).code == "ROUTINE"
    assert SexValue.objects.get(means_unknown=True).code == "U"
    # The laboratory's own records, added through the role-checked services, are left out.
    assert not CaseType.objects.filter(code__in=("DERM", "REVIEW")).exists()
    assert not Procedure.objects.filter(code="SHAVE").exists()
    assert not Priority.objects.filter(code="ASAP").exists()


def test_the_seed_with_its_account_as_it_was_adds_the_laboratorys_own_records(
    seeded_without_lists,
):
    call_command("seed_demo", verbosity=0)
    assert CaseType.objects.filter(code="DERM").exists()
    assert not CaseType.objects.get(code="REVIEW").is_active


def test_the_seed_says_how_many_records_it_left_out(seeded_without_lists, capsys):
    supervisor = seeded_without_lists
    supervisor.groups.remove(Group.objects.get(name="supervisor"))
    call_command("seed_demo")
    assert "Reference lists: left out" in capsys.readouterr().out


# C2: a starter record the lists refuse is not pending.


def test_a_starter_record_the_lists_refuse_does_not_keep_setup_asking():
    Priority.objects.create(code="URGENT", name="STAT", position=5)
    first = first_run()
    assert any("Left out the starter priority STAT" in w for w in first.warnings)
    assert not Priority.objects.filter(code="STAT").exists()
    assert not missing_starter()
    events = AuditEvent.objects.count()
    for _ in range(2):
        without = setup_lab()
        assert not starter_warning(without), without.warnings
        assert not without.changed
    assert AuditEvent.objects.count() == events


def test_a_starter_record_becomes_pending_again_once_the_lists_accept_it(keeper):
    own = Priority.objects.create(code="URGENT", name="STAT", position=5)
    first_run()
    assert not missing_starter()
    own.is_active = False
    own.save()
    assert missing_starter()
    assert starter_warning(setup_lab())
    result = setup_lab(username="owner")
    assert result.changed
    assert Priority.objects.get(code="STAT").name == "STAT"
    assert not missing_starter()


def test_a_missing_code_the_lists_accept_is_pending_and_loads():
    first_run()
    assert not missing_starter()
    # Nothing deletes a starter record; a fresh database without one is the same question.
    with connection.cursor() as cursor:
        cursor.execute("TRUNCATE catalog_fixative CASCADE")
    assert missing_starter()
    assert starter_warning(setup_lab())
    assert setup_lab(username="owner").changed
    assert Fixative.objects.filter(code="NBF").exists()


def test_a_prefix_in_use_by_the_laboratory_is_not_pending(keeper):
    CaseType.objects.create(code="SURGICAL", name="Surgery", kind="surgical", prefix="S")
    first_run()
    assert not CaseType.objects.filter(code="SURG").exists()
    assert not missing_starter()
    assert not starter_warning(setup_lab())


def test_a_taken_mark_does_not_hold_back_the_record_it_would_have_marked(keeper):
    SexValue.objects.create(code="X", name="Not stated", position=5, means_unknown=True)
    result = load_starter(actor=keeper, reason="Test")
    assert (SexValue, "U") in result.added
    assert not SexValue.objects.get(code="U").means_unknown
    assert not missing_starter()


# C3: the record's id and the revision are typed at the boundary.


@everything
def test_an_instance_of_the_model_is_accepted_as_the_record(kind, keeper, existing):
    obj = existing[kind.key]
    kind.update(
        actor=keeper,
        **{kind.id_kw: obj},
        expected_revision=obj.revision,
        reason="By instance",
        name="Renamed by instance",
    )
    obj.refresh_from_db()
    assert obj.name == "Renamed by instance" and obj.revision == 2


@everything
@pytest.mark.parametrize(
    "bad_id", ["text", True, 1.0, None, 0, -1], ids=["text", "true", "float", "none", "0", "-1"]
)
def test_a_record_id_that_is_not_a_whole_number_is_refused(kind, keeper, existing, bad_id):
    obj = existing[kind.key]
    pk = str(obj.pk) if bad_id == "text" else bad_id
    with pytest.raises(ValidationError):
        kind.update(
            actor=keeper,
            **{kind.id_kw: pk},
            expected_revision=obj.revision,
            reason="Typed",
            name="Not saved",
        )
    obj.refresh_from_db()
    assert obj.revision == 1 and obj.name != "Not saved"


@everything
def test_an_instance_of_another_model_is_refused(kind, keeper, existing):
    obj = existing[kind.key]
    other = next(o for key, o in existing.items() if key != kind.key)
    with pytest.raises(ValidationError):
        kind.update(
            actor=keeper,
            **{kind.id_kw: other},
            expected_revision=obj.revision,
            reason="Typed",
            name="Not saved",
        )


@everything
@pytest.mark.parametrize(
    "revision", ["1", True, 1.0, None, 0], ids=["text", "true", "float", "none", "0"]
)
def test_a_revision_that_is_not_a_whole_number_is_refused(kind, keeper, existing, revision):
    obj = existing[kind.key]
    with pytest.raises(ValidationError) as raised:
        kind.update(
            actor=keeper,
            **{kind.id_kw: obj.pk},
            expected_revision=revision,
            reason="Typed",
            name="Not saved",
        )
    assert "revision is not readable" in str(raised.value)
    obj.refresh_from_db()
    assert obj.revision == 1 and obj.name != "Not saved"


@everything
def test_a_missing_record_is_still_a_stale_form(kind, keeper, existing):
    with pytest.raises(ValidationError) as raised:
        kind.update(
            actor=keeper,
            **{kind.id_kw: 999_999},
            expected_revision=1,
            reason="Typed",
            name="Not saved",
        )
    assert "changed. Reload" in str(raised.value)
