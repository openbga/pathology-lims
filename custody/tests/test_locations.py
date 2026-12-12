"""Location catalog edits are revisioned, attributable and retained."""

from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction

from core.models import AuditEvent
from custody import services
from custody.models import Location, LocationKind, LocationRevision
from custody.selectors import locations
from custody.tests.helpers import edit, location

pytestmark = pytest.mark.django_db


def test_supervisor_and_administrator_catalog(supervisor, make_user):
    admin = make_user("location-admin", "admin")
    for kind in LocationKind:
        place = services.create_location(
            actor=admin, code=f"  {kind}  ", kind=kind, name=f"  {kind.label} "
        )
        assert place.code == kind.upper() and place.name == kind.label
        assert place.revision == 1 and place.is_active
        assert place.revisions.get().name == place.name
    assert locations(supervisor).count() == len(LocationKind)
    changed = edit(supervisor, place, name="Sending office", kind="office", reason="  Moved.  ")
    assert changed.revision == 2 and changed.kind == "office"
    assert list(changed.revisions.order_by("revision").values_list("name", flat=True)) == [
        place.name,
        "Sending office",
    ]
    created = AuditEvent.objects.get(action=services.CREATED, object_id=place.pk)
    changed_event = AuditEvent.objects.get(action=services.UPDATED)
    assert created.actor == admin and changed_event.actor == supervisor
    assert changed_event.reason == "Moved."
    assert created.after == changed_event.before and changed_event.after["name"] == changed.name


def test_no_duplicate_active_name_or_reusable_code(supervisor):
    bench = location(supervisor)
    with pytest.raises(ValidationError):
        services.create_location(
            actor=supervisor, code="other", name=bench.name.upper(), kind="bench"
        )
    retired = edit(supervisor, bench, is_active=False)
    other = services.create_location(actor=supervisor, code="other", name=bench.name, kind="bench")
    with pytest.raises(ValidationError):
        location(supervisor, code="bench")
    with pytest.raises(ValidationError):
        edit(supervisor, retired, is_active=True)
    with pytest.raises(ValidationError, match="changed"):
        edit(supervisor, bench, name="Outdated change")
    assert set(locations(supervisor)) == {retired, other}
    assert LocationRevision.objects.count() == 3


def test_validation_cannot_change_a_saved_location(supervisor):
    place = location(supervisor)
    for change in [
        dict(name="  "),
        dict(name="a" * 121),
        dict(name="\x00"),
        dict(name="\ud888"),
        dict(kind="somewhere"),
        dict(is_active=1),
        dict(expected_revision=True),
        dict(name="New", reason="  "),
        dict(name="New", reason="a" * 1001),
        {},
    ]:
        with pytest.raises(ValidationError):
            edit(supervisor, place, **change)
    for code in ("", None, True, "A B", "Ü", "A" * 21, "X\x00"):
        with pytest.raises(ValidationError):
            services.create_location(actor=supervisor, code=code, name="Desk", kind="office")
    assert Location.objects.get().revision == 1 and LocationRevision.objects.count() == 1


def test_only_supervisors_or_administrators_can_manage_locations(
    supervisor, accessioner, histotechnologist, assistant, billing, make_user, clinic
):
    place = location(supervisor)
    for user in [
        accessioner,
        histotechnologist,
        assistant,
        billing,
        make_user("unprivileged", is_superuser=True, is_staff=True),
        make_user("external", client=clinic),
    ]:
        with pytest.raises(PermissionDenied):
            locations(user)
        with pytest.raises(PermissionDenied):
            location(user, "DENIED")
        with pytest.raises(PermissionDenied):
            edit(user, place, is_active=False)
    supervisor.groups.clear()
    with pytest.raises(PermissionDenied):
        edit(supervisor, place, name="Out of date")
    assert LocationRevision.objects.count() == 1


def test_failed_audit_also_rolls_back_location_revisions(supervisor, monkeypatch):
    place = location(supervisor)

    def fail(**kwargs):
        raise RuntimeError("Synthetic audit failure")

    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(RuntimeError, match="Synthetic"):
        edit(supervisor, place, name="New")
    with pytest.raises(RuntimeError, match="Synthetic"):
        location(supervisor, "OTHER")
    assert Location.objects.get().name == place.name and LocationRevision.objects.count() == 1


def test_database_preserves_keys_revisions_and_history(supervisor):
    place = location(supervisor)
    for change in [
        dict(code="OTHER", revision=2),
        dict(revision=2),
        dict(name="Unsafe"),
        dict(id=place.pk + 20, revision=2),
    ]:
        with pytest.raises(DatabaseError), transaction.atomic():
            Location.objects.update(**change)
    with pytest.raises(DatabaseError), transaction.atomic():
        LocationRevision.objects.update(name="Rewritten")
    with pytest.raises(DatabaseError), transaction.atomic():
        LocationRevision.objects.create(
            location=place,
            name="Made up",
            code=place.code,
            kind=place.kind,
            is_active=True,
            revision=2,
        )
    with connection.cursor() as cursor:
        for table in ("custody_locationrevision", "custody_location"):
            with pytest.raises(DatabaseError), transaction.atomic():
                cursor.execute(f"DELETE FROM {table}")
        guard = import_module("custody.migrations.0001_initial").REVERSE
        with pytest.raises(DatabaseError, match="must be retained"), transaction.atomic():
            cursor.execute(guard)


@pytest.mark.parametrize("before,after", [("bench", "external"), ("external", "office")])
def test_used_locations_cannot_switch_between_internal_and_external(
    case, material, supervisor, before, after
):
    from custody.tests.helpers import move

    place = location(supervisor, "PLACE", before)
    move(supervisor, case, material.part, place)
    with pytest.raises(ValidationError, match="custody history"):
        edit(supervisor, place, kind=after)
    with pytest.raises(DatabaseError, match="cannot switch"), transaction.atomic():
        Location.objects.filter(pk=place.pk).update(kind=after, revision=2)
    assert Location.objects.get().kind == before
    if before == "bench":
        assert edit(supervisor, place, kind="storage").kind == "storage"
