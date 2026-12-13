"""A referral laboratory keeps its code, reviewed place and exact prior identities."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction

from accounts.acting import close_access, hold_actor
from accounts.roles import ROLES
from cases.tests.conftest import billing as billing
from cases.tests.conftest import clinic as clinic
from cases.tests.conftest import make_user as make_user
from cases.tests.conftest import supervisor as supervisor
from core.audit import record_event, snapshot
from core.models import AuditEvent
from custody.tests.helpers import edit, location
from labels.tests.test_concurrency import waiting
from referrals import directory
from referrals.models import Laboratory, LaboratoryRevision
from referrals.permissions import can_manage_laboratories

pytestmark = pytest.mark.django_db

NAME = "Synthetic laboratory"
ADDRESS = "19 rue Exemple\nRégion fictive\nPays imaginaire"


def outside(actor, code="NORTH"):
    return location(actor, code, "external")


def revision(place):
    return place.revisions.get(revision=place.revision)


def register(actor, place, **changes):
    return directory.create_laboratory(
        **(
            dict(
                actor=actor,
                code="  lab-01 ",
                name=f" {NAME} ",
                address=f" {ADDRESS}\n",
                location_revision_id=revision(place).pk,
            )
            | changes
        )
    )


def change(actor, laboratory, **changes):
    return directory.update_laboratory(
        **(
            dict(
                actor=actor,
                laboratory_id=laboratory.pk,
                expected_revision=laboratory.revision,
                name=laboratory.name,
                address=laboratory.address,
                location_revision_id=laboratory.location_revision_id,
                is_active=laboratory.is_active,
                reason="  Corrected the directory.  ",
            )
            | changes
        )
    )


def test_one_code_per_site_and_attributed_history(supervisor, make_user, billing):
    admin = make_user("directory-admin", "admin")
    north, south = outside(supervisor), outside(supervisor, "SOUTH")
    assert list(directory.external_locations(admin)) == [revision(north), revision(south)]
    original = register(admin, north)
    second = register(supervisor, south, code="SOUTH", address="6 Example Lane\nExample Territory")
    assert original.name == second.name == NAME
    assert original.code == "LAB-01" and original.address == ADDRESS
    assert not directory.external_locations(admin).exists()
    assert list(directory.laboratories(billing)) == [original, second]
    first, other = directory.offered(billing)
    assert first.laboratory == original and first.location_revision == revision(north)
    assert directory.hold_revisions(billing, [other.pk, first.pk]) == (other, first)
    corrected = change(supervisor, original, address="Corrected house number\nExample Territory")
    retired = change(admin, corrected, is_active=False)
    assert list(directory.offered(billing)) == [other]
    assert directory.laboratories(billing).get(pk=original.pk) == retired
    assert not directory.external_locations(admin).exists()
    with pytest.raises(ValidationError, match="changed"):
        directory.hold_revisions(billing, [first.pk])
    restored = change(admin, retired, is_active=True)
    records = list(restored.revisions.order_by("revision"))
    assert records[0] == first
    assert first.name == NAME and first.address == ADDRESS
    assert [row.revision for row in records] == [1, 2, 3, 4]
    assert [row.is_active for row in records] == [True, True, False, True]
    assert [row.actor for row in records] == [admin, supervisor, admin, admin]
    assert list(directory.offered(billing)) == [records[-1], other]
    before = {}
    for row in records:
        event = row.audit_event
        assert event.actor == row.actor and event.occurred_at == row.recorded_at
        assert event.object_id == str(original.pk) and event.object_type == "referrals.laboratory"
        assert event.action == (directory.CREATED if row.revision == 1 else directory.UPDATED)
        assert (
            event.reason == row.reason == ("" if row.revision == 1 else "Corrected the directory.")
        )
        assert event.before == before
        assert event.after["address"] == row.address
        assert event.after["location_revision"] == revision(north).pk
        before = event.after


def test_text_limits_apply_after_normalizing_line_endings(supervisor):
    first = "A" * 500
    second = "B" * 498
    line = f"{first}\n{second}C"
    lab = register(supervisor, outside(supervisor), address=f"{first}\r\n{second}C")
    assert len(line) == 1000 and lab.address == lab.revisions.get().address == line
    with pytest.raises(ValidationError, match="Change at least one detail"):
        change(supervisor, lab, address=line.replace("\n", "\r"))
    with pytest.raises(ValidationError) as error:
        change(supervisor, lab, is_active=False, reason=f"{first}\r\n{second}CC")
    assert "reason" in error.value.message_dict

    retired = change(supervisor, lab, is_active=False, reason=line.replace("\n", "\r\n"))
    last = retired.revisions.get(revision=2)
    assert last.reason == last.audit_event.reason == line
    assert AuditEvent.objects.filter(object_type="referrals.laboratory").count() == 2


@pytest.mark.parametrize("retire", [False, True])
def test_legacy_line_endings_do_not_change_history_or_prevent_a_real_revision(supervisor, retire):
    place = outside(supervisor)
    legacy_address = "19 rue Exemple\r\nRégion fictive\rPays imaginaire"
    original = Laboratory.objects.create(
        code="LAB-01",
        name=NAME,
        address=legacy_address,
        location=place,
        location_revision=revision(place),
    )
    event = record_event(
        actor=supervisor,
        action=directory.CREATED,
        obj=original,
        after=snapshot(original) | {"revision": 1},
    )
    first = LaboratoryRevision.objects.create(
        laboratory=original,
        revision=1,
        code=original.code,
        name=NAME,
        address=legacy_address,
        location_revision=original.location_revision,
        is_active=True,
        actor=supervisor,
        recorded_at=event.occurred_at,
        audit_event=event,
    )

    with pytest.raises(ValidationError, match="Change at least one detail"):
        change(supervisor, original, address=ADDRESS)
    original.refresh_from_db()
    assert original.revision == 1 and original.address == legacy_address
    assert AuditEvent.objects.filter(object_type="referrals.laboratory").count() == 1

    current_place = (
        edit(supervisor, place, is_active=False)
        if retire
        else edit(supervisor, place, name="Synthetic receiving office")
    )
    if retire:
        with pytest.raises(ValidationError, match="outside"):
            change(
                supervisor,
                original,
                address=f"{ADDRESS} corrected",
                is_active=False,
                location_revision_id=revision(current_place).pk,
            )
    changed = change(
        supervisor,
        original,
        address=ADDRESS,
        is_active=not retire,
        location_revision_id=revision(current_place).pk,
    )
    expected_address = legacy_address if retire else ADDRESS
    assert changed.revision == 2 and changed.address == expected_address
    assert changed.is_active is not retire
    expected_place = original.location_revision if retire else revision(current_place)
    assert changed.location_revision == expected_place
    latest = changed.revisions.get(revision=2)
    assert latest.address == latest.audit_event.after["address"] == expected_address
    first.refresh_from_db()
    assert first.address == first.audit_event.after["address"] == legacy_address
    assert latest.audit_event.before == first.audit_event.after

    if retire:
        restored_place = edit(supervisor, current_place, is_active=True)
        restored = change(
            supervisor,
            changed,
            is_active=True,
            location_revision_id=revision(restored_place).pk,
        )
        assert restored.address == restored.revisions.get(revision=3).address == ADDRESS
        latest.refresh_from_db()
        assert latest.address == latest.audit_event.after["address"] == legacy_address


def test_only_active_staff_read_and_only_managers_write(supervisor, make_user, clinic):
    place = outside(supervisor)
    lab = register(supervisor, place)
    first = lab.revisions.get()
    for role in ROLES:
        user = make_user(f"directory-{role}", role)
        assert directory.laboratories(user).get() == lab
        assert directory.offered(user).get() == first
        if role in ("admin", "supervisor"):
            assert can_manage_laboratories(user)
            continue
        assert not can_manage_laboratories(user)
        with pytest.raises(PermissionDenied):
            directory.external_locations(user)
        with pytest.raises(PermissionDenied):
            register(user, place)
        with pytest.raises(PermissionDenied):
            change(user, lab, is_active=False)
    supervisor.groups.clear()
    inactive = make_user("directory-inactive", "admin")
    type(inactive).objects.filter(pk=inactive.pk).update(is_active=False)
    for user in (
        supervisor,
        inactive,
        make_user("directory-portal", client=clinic),
        make_user("directory-console", is_staff=True, is_superuser=True),
    ):
        for read in (directory.laboratories, directory.offered, directory.external_locations):
            with pytest.raises(PermissionDenied):
                read(user)
        with pytest.raises(PermissionDenied):
            directory.hold_revisions(user, [first.pk])
        with pytest.raises(PermissionDenied):
            register(user, place)
        with pytest.raises(PermissionDenied):
            change(user, lab, is_active=False)
    assert LaboratoryRevision.objects.get() == first


def test_permanent_code_and_place_even_after_retirement(supervisor):
    place = outside(supervisor)
    other = outside(supervisor, "OTHER")
    retired = register(supervisor, place, is_active=False)
    assert not directory.offered(supervisor).exists()
    for site, code, key in ((other, "lab-01", "code"), (place, "new", "location")):
        with pytest.raises(ValidationError) as error:
            register(supervisor, site, code=code)
        assert key in error.value.message_dict
    with pytest.raises(ValidationError, match="changed"):
        change(supervisor, retired, is_active=True, location_revision_id=revision(other).pk)
    restored = change(supervisor, retired, is_active=True)
    assert directory.offered(supervisor).get().laboratory == restored


def test_place_must_be_current_external_and_active(supervisor):
    internal = location(supervisor)
    prior = outside(supervisor)
    retired = edit(supervisor, prior, is_active=False)
    assert not directory.external_locations(supervisor).exists()
    for place in (internal, prior, retired):
        with pytest.raises(ValidationError):
            register(supervisor, place)
    assert not Laboratory.objects.exists()


@pytest.mark.parametrize("alteration", ["rename", "retire", "internal"])
def test_custody_edits_need_fresh_review_even_if_the_place_returns(supervisor, alteration):
    place = outside(supervisor)
    lab = register(supervisor, place)
    first = lab.revisions.get()
    edits = {
        "rename": dict(name="Synthetic receiving office"),
        "retire": dict(is_active=False),
        "internal": dict(kind="office"),
    }
    changed = edit(supervisor, place, **edits[alteration])
    assert not directory.offered(supervisor).exists()
    assert directory.laboratories(supervisor).get().needs_review
    with pytest.raises(ValidationError, match="changed"):
        directory.hold_revisions(supervisor, [first.pk])
    with pytest.raises(ValidationError, match="changed"):
        change(supervisor, lab, is_active=False)
    if alteration != "rename":
        with pytest.raises(ValidationError, match="outside"):
            change(supervisor, lab, location_revision_id=revision(changed).pk)
        changed = edit(supervisor, changed, is_active=True, kind="external")
        assert not directory.offered(supervisor).exists()
    current = directory.laboratories(supervisor).get()
    assert current.current_location_revision_id == revision(changed).pk
    reviewed = change(supervisor, lab, location_revision_id=current.current_location_revision_id)
    assert not directory.laboratories(supervisor).get().needs_review
    assert reviewed.revision == 2
    latest = directory.offered(supervisor).get()
    assert latest.location_revision == revision(changed)
    assert directory.hold_revisions(supervisor, [latest.pk]) == (latest,)
    with pytest.raises(ValidationError, match="changed"):
        directory.hold_revisions(supervisor, [first.pk])
    first.refresh_from_db()
    assert first.location_revision == revision(place)
    assert first.address == ADDRESS


def test_retire_with_current_evidence_when_a_place_has_closed(supervisor):
    place = outside(supervisor)
    lab = register(supervisor, place)
    closed = edit(supervisor, place, is_active=False)
    reviewed = revision(closed).pk
    with pytest.raises(ValidationError, match="outside"):
        change(supervisor, lab, is_active=False, name="Other", location_revision_id=reviewed)
    retired = change(supervisor, lab, is_active=False, location_revision_id=reviewed)
    assert retired.location_revision_id == lab.location_revision_id
    assert not retired.is_active and not directory.offered(supervisor).exists()
    with pytest.raises(ValidationError, match="outside"):
        change(supervisor, retired, is_active=True, location_revision_id=reviewed)
    restored = edit(supervisor, closed, is_active=True)
    assert not directory.offered(supervisor).exists()
    change(supervisor, retired, is_active=True, location_revision_id=revision(restored).pk)
    assert directory.offered(supervisor).get().revision == 3


def test_invalid_values_no_change_and_stale_evidence_cannot_change_the_directory(supervisor):
    place = outside(supervisor)
    for code in (None, True, "", "A B", "A" * 21, "A\x00", "A\ud888"):
        with pytest.raises(ValidationError):
            register(supervisor, place, code=code)
    lab = register(supervisor, place)
    for fields in (
        {},
        dict(is_active=1),
        dict(name=" "),
        dict(address="\n\t"),
        dict(name="A" * 161),
        dict(address="A" * 1001),
        dict(name="\ud888"),
        dict(address="A\x00"),
        dict(name=123),
        dict(address=None),
        dict(is_active=False, reason="\u00a0"),
        dict(is_active=False, reason="A" * 1001),
        dict(name="New", expected_revision=True),
        dict(name="New", location_revision_id=True),
        dict(name="New", laboratory_id=2**63),
    ):
        with pytest.raises(ValidationError):
            change(supervisor, lab, **fields)
    first = lab.revisions.get()
    for choices in ([], [True], [first.pk, first.pk], [first.pk, 2**63], [first.pk + 1], "1"):
        with pytest.raises(ValidationError):
            directory.hold_revisions(supervisor, choices)
    corrected = change(supervisor, lab, name="New")
    with pytest.raises(ValidationError):
        change(supervisor, lab, is_active=False)
    assert Laboratory.objects.get().name == corrected.name
    assert LaboratoryRevision.objects.count() == 2


def test_failed_audit_rolls_back_the_laboratory_and_its_revisions(supervisor, monkeypatch):
    lab = register(supervisor, outside(supervisor))
    other = outside(supervisor, "OTHER")

    def failure(**kwargs):
        raise RuntimeError("Synthetic audit failure")

    monkeypatch.setattr(directory, "record_event", failure)
    with pytest.raises(RuntimeError, match="audit failure"):
        change(supervisor, lab, name="New name")
    with pytest.raises(RuntimeError, match="audit failure"):
        register(supervisor, other, code="SECOND")
    assert Laboratory.objects.get().name == NAME
    assert LaboratoryRevision.objects.get().revision == 1
    assert AuditEvent.objects.filter(object_type="referrals.laboratory").count() == 1


def test_sql_preserves_the_permanent_identity_and_every_revision(supervisor):
    place = outside(supervisor)
    lab = register(supervisor, place)
    other = outside(supervisor, "OTHER")
    for values in (
        dict(code="DIFFERENT", revision=2),
        dict(id=lab.pk + 1, name="Different", revision=2),
        dict(location_id=other.pk, location_revision_id=revision(other).pk, revision=2),
        dict(location_revision_id=revision(other).pk, revision=2),
        dict(name="Different"),
        dict(name="Different", revision=3),
        dict(address="\u00a0", revision=2),
        dict(revision=2),
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            Laboratory.objects.update(**values)
    with pytest.raises(DatabaseError), transaction.atomic():
        LaboratoryRevision.objects.update(address="Rewritten")
    with connection.cursor() as cursor:
        for table in ("referrals_laboratoryrevision", "referrals_laboratory"):
            with pytest.raises(DatabaseError), transaction.atomic():
                cursor.execute(f"DELETE FROM {table}")
        with pytest.raises(DatabaseError, match="attributed laboratory"), transaction.atomic():
            cursor.execute("UPDATE referrals_laboratory SET name = 'Edited', revision = 2")
            cursor.execute("SET CONSTRAINTS referrals_laboratory_frozen IMMEDIATE")
    edit(supervisor, place, name="New outside location name")
    with pytest.raises(DatabaseError, match="current active outside"), transaction.atomic():
        Laboratory.objects.update(name="New name", revision=2)
    assert Laboratory.objects.get().revision == LaboratoryRevision.objects.get().revision == 1


def test_sql_requires_a_matching_authorized_audit_and_snapshot(supervisor, billing):
    lab = register(supervisor, outside(supervisor))
    previous = lab.revisions.get().audit_event.after
    for mismatch in ("actor", "reason", "snapshot", "history", "after", "action", "time"):
        with pytest.raises(DatabaseError, match="attributed history"), transaction.atomic():
            Laboratory.objects.update(address="Edited", revision=2)
            actor = billing if mismatch == "actor" else supervisor
            reason = " " if mismatch == "reason" else "Corrected the address."
            event = directory.record_event(
                actor=actor,
                action=directory.CREATED if mismatch == "action" else directory.UPDATED,
                obj=lab,
                before={} if mismatch == "history" else previous,
                after={} if mismatch == "after" else previous | dict(address="Edited", revision=2),
                reason=reason,
            )
            LaboratoryRevision.objects.create(
                laboratory=lab,
                revision=2,
                code=lab.code,
                name=lab.name,
                address="Mismatched" if mismatch == "snapshot" else "Edited",
                location_revision_id=lab.location_revision_id,
                is_active=True,
                actor=actor,
                reason=reason,
                recorded_at=lab.revisions.get().recorded_at
                if mismatch == "time"
                else event.occurred_at,
                audit_event=event,
            )
    assert Laboratory.objects.get().address == ADDRESS
    assert LaboratoryRevision.objects.get().revision == 1
    assert AuditEvent.objects.filter(object_type="referrals.laboratory").count() == 1


def test_an_audit_record_alone_guards_reversal(supervisor):
    AuditEvent.objects.create(
        actor=supervisor,
        action=directory.CREATED,
        object_type="referrals.laboratory",
        object_id="1",
    )
    reverse = import_module("referrals.migrations.0001_initial").REVERSE
    with pytest.raises(DatabaseError, match="history must be retained"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(reverse)


@pytest.mark.django_db(transaction=True)
def test_upgrade_and_reversal_leave_existing_custody_alone(supervisor):
    from django.db.migrations.executor import MigrationExecutor

    place = outside(supervisor)
    prior = revision(place)
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        previous = executor.migrate([("referrals", None)])
        assert Laboratory._meta.db_table not in connection.introspection.table_names()
        old = previous.apps.get_model("custody", "LocationRevision")
        assert old.objects.get(pk=prior.pk).name == place.name
    finally:
        MigrationExecutor(connection).migrate(heads)
    assert revision(place) == prior and not Laboratory.objects.exists()
    lab = register(supervisor, place)
    try:
        with pytest.raises(DatabaseError, match="history must be retained"):
            MigrationExecutor(connection).migrate([("referrals", None)])
    finally:
        MigrationExecutor(connection).migrate(heads)
    assert directory.offered(supervisor).get().laboratory == lab


@pytest.mark.django_db(transaction=True)
def test_read_committed_required_for_service_sql_and_reversal(supervisor):
    lab = register(supervisor, outside(supervisor))
    first = lab.revisions.get()
    reverse = import_module("referrals.migrations.0001_initial").REVERSE
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            with pytest.raises(ValidationError, match="READ COMMITTED"):
                change(supervisor, lab, name="Different")
            with pytest.raises(ValidationError, match="READ COMMITTED"):
                directory.hold_revisions(supervisor, [first.pk])
            with pytest.raises(DatabaseError, match="READ COMMITTED"), transaction.atomic():
                Laboratory.objects.update(name="Different", revision=2)
            with pytest.raises(DatabaseError, match="READ COMMITTED"), transaction.atomic():
                cursor.execute(reverse)
    assert LaboratoryRevision.objects.get() == first


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("collision", ["code", "location"])
def test_competing_registrations_raise_an_input_error(supervisor, collision):
    place = outside(supervisor)
    other = outside(supervisor, "OTHER")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first = register(supervisor, place)
            pending = waiting(
                pool,
                register,
                supervisor,
                other if collision == "code" else place,
                code=first.code if collision == "code" else "SECOND",
            )
        with pytest.raises(ValidationError) as error:
            pending.result(timeout=20)
    assert collision in error.value.message_dict
    assert Laboratory.objects.get() == first and LaboratoryRevision.objects.count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("prior", ["role", "laboratory", "place", "rollback"])
def test_edits_recheck_the_actor_laboratory_and_place_after_waits(supervisor, prior):
    place = outside(supervisor)
    lab = register(supervisor, place)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if prior == "role":
                close_access([supervisor.pk])
                supervisor.groups.clear()
            elif prior == "place":
                edit(supervisor, place, name="Revised outside location")
            else:
                change(supervisor, lab, name="Earlier")
            pending = waiting(pool, change, supervisor, lab, name="Pending")
            if prior == "rollback":
                transaction.set_rollback(True)
        if prior == "rollback":
            assert pending.result(timeout=20).name == "Pending"
        else:
            with pytest.raises(PermissionDenied if prior == "role" else ValidationError):
                pending.result(timeout=20)
    expected = {"laboratory": "Earlier", "rollback": "Pending"}.get(prior, NAME)
    assert Laboratory.objects.get().name == expected
    assert LaboratoryRevision.objects.count() == (2 if expected != NAME else 1)


@transaction.atomic
def held(user, pk):
    return directory.hold_revisions(hold_actor(user), [pk])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("which", ["laboratory", "place"])
def test_selection_rechecks_a_queued_change(supervisor, billing, which):
    place = outside(supervisor)
    lab = register(supervisor, place)
    first = lab.revisions.get()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if which == "laboratory":
                change(supervisor, lab, is_active=False)
            else:
                edit(supervisor, place, name="Changed")
            pending = waiting(pool, held, billing, first.pk)
        with pytest.raises(ValidationError, match="changed"):
            pending.result(timeout=20)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("which", ["laboratory", "place", "additional"])
def test_reviewed_locations_remain_locked_for_the_callers_transaction(supervisor, billing, which):
    other = location(supervisor)
    place = outside(supervisor)
    lab = register(supervisor, place)
    first = lab.revisions.get()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            result = directory.hold_revisions(
                hold_actor(billing), [first.pk], location_ids=[other.pk, None]
            )
            assert result == (first,)
            if which == "laboratory":
                pending = waiting(pool, change, supervisor, lab, is_active=False)
            else:
                selected = place if which == "place" else other
                pending = waiting(pool, edit, supervisor, selected, is_active=False)
        assert not pending.result(timeout=20).is_active
