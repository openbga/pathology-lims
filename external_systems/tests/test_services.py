"""Keeping the register and linking slides: who may, what is refused, what is audited, and what the
database refuses whatever writes it."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction

from cases.tests.issued import cancel_case
from core.models import AuditEvent
from external_systems import services
from external_systems.models import ExternalSystem, SlideImage

from .conftest import BASE, IMAGE

pytestmark = pytest.mark.django_db


def refused(call, *args, **kwargs):
    with pytest.raises(ValidationError) as caught:
        call(*args, **kwargs)
    return " ".join(caught.value.messages)


def test_an_administrator_adds_and_changes_a_system(administrator, system, change):
    change(name="Image archive", address="https://archive.example.org/", reason="New server")
    system.refresh_from_db()
    assert (system.name, system.address, system.revision) == (
        "Image archive",
        "https://archive.example.org/",
        2,
    )
    created, updated = AuditEvent.objects.filter(
        object_type="external_systems.externalsystem"
    ).order_by("occurred_at")
    assert (created.action, updated.action) == (
        "external_system.created",
        "external_system.updated",
    )
    assert (updated.actor, updated.reason) == (administrator, "New server")
    assert updated.before["address"] == BASE


@pytest.mark.parametrize("role", ["supervisor", "histotechnologist", "pathologist"])
def test_no_other_role_keeps_the_register(make_user, system, change, role):
    actor = make_user("other", role)
    with pytest.raises(PermissionDenied):
        services.create_system(actor=actor, name="Another", address=BASE)
    with pytest.raises(PermissionDenied):
        change(actor=actor, name="Another")
    assert ExternalSystem.objects.get().name == system.name


def test_what_the_register_refuses(administrator, system, change):
    create = services.create_system
    assert "already has this name" in refused(
        create, actor=administrator, name="SLIDE  images", address=BASE
    )
    # An invisible character does not make a second system that looks the same.
    assert "already has this name" in refused(
        create, actor=administrator, name="Slide\u200b images", address=BASE
    )
    assert "Give the system a name" in refused(create, actor=administrator, name=" ", address=BASE)
    assert "https://" in refused(
        create, actor=administrator, name="New", address="http://images.example.org/"
    )
    assert refused(change) == services.NO_CHANGE
    assert "reason is required" in refused(change, name="New", reason=" ")
    assert refused(change, name="New", expected_revision=9) == services.CHANGED
    change(is_active=False)
    # A retired system's name is free, and then refuses its return.
    create(actor=administrator, name="Slide images", address=BASE)
    assert "already has this name" in refused(change, is_active=True)


def test_a_link_is_added_removed_with_a_reason_and_added_again(
    add, histotechnologist, case, slides
):
    image = add()
    assert (image.address, image.added_by) == (IMAGE, histotechnologist)
    assert refused(add) == services.ONE_LINK
    remove = {"actor": histotechnologist, "case_id": case.pk, "image_id": image.pk}
    assert "reason is required" in refused(services.remove_image, **remove, reason=" ")
    services.remove_image(**remove, reason="Showed slide A1-2")
    assert refused(services.remove_image, **remove, reason="Again") == services.ALREADY_REMOVED
    add(address=f"{IMAGE}3")
    assert SlideImage.objects.filter(slide=slides[0]).count() == 2
    added, removed, _again = AuditEvent.objects.filter(
        object_type="external_systems.slideimage"
    ).order_by("occurred_at")
    assert added.after["slide"] == f"{case.number}-A1-1"
    assert added.after["system_name"] == "Slide images"
    assert removed.reason == "Showed slide A1-2"
    # The address another system wrote stays on the link and out of the change history.
    assert "example.org" not in f"{added.after}{removed.before}{removed.after}"


@pytest.mark.parametrize("role", ["pathologist", "client_services", "billing"])
def test_other_roles_do_not_change_links(make_user, add, case, role):
    image = add()
    actor = make_user("other", role)
    with pytest.raises(PermissionDenied):
        add(actor=actor)
    with pytest.raises(PermissionDenied):
        services.remove_image(actor=actor, case_id=case.pk, image_id=image.pk, reason="No")


def test_what_a_link_refuses(add, change, administrator, accessioner, case, another_case):
    assert "own host" in refused(add, address="https://other.example.org/viewer/?id=42")
    assert "https://" in refused(add, address="javascript:alert(1)")
    assert refused(add, system_id=999) == services.SYSTEM_MISSING
    assert refused(add, slide_id=999) == services.SLIDE_MISSING
    assert refused(add, case_id=another_case.pk) == services.SLIDE_MISSING
    image = add()
    remove = {"actor": administrator, "image_id": image.pk, "reason": "Wrong"}
    assert (
        refused(services.remove_image, case_id=another_case.pk, **remove) == services.SLIDE_MISSING
    )
    cancel_case(actor=accessioner, case_id=case.pk, reason="Accessioned twice")
    assert refused(services.remove_image, case_id=case.pk, **remove) == services.SLIDE_MISSING
    assert refused(add) == services.SLIDE_MISSING


def test_a_retired_system_takes_no_new_link(add, change):
    change(is_active=False)
    assert refused(add) == services.SYSTEM_INACTIVE


def test_the_database_keeps_every_link_and_system(add, system, slides, histotechnologist):
    image = add()
    rows = SlideImage.objects.filter(pk=image.pk)
    for attempt in (
        rows.delete,
        ExternalSystem.objects.filter(pk=system.pk)._raw_delete,
        lambda: rows.update(address=f"{IMAGE}9"),
        lambda: rows.update(removed_at=image.added_at),
        lambda: SlideImage.objects.create(
            slide=slides[0], system=system, address=IMAGE, added_by=histotechnologist
        ),
        lambda: SlideImage.objects.create(
            slide=slides[1], system=system, address="http://x", added_by=histotechnologist
        ),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            attempt() if attempt.__name__ != "_raw_delete" else attempt("default")
    rows.update(removed_at=image.added_at, removed_by=histotechnologist, removal_reason="Wrong")
    with pytest.raises(IntegrityError), transaction.atomic():
        rows.update(removed_at=None, removed_by=None, removal_reason="")


@pytest.mark.django_db(transaction=True)
def test_two_people_linking_one_slide_leave_one_link(add):
    ready = Barrier(2)

    def send(number):
        try:
            ready.wait(10)
            return add(address=f"{IMAGE}{number}")
        except ValidationError as exc:
            return exc.messages
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, range(2)))
    assert [services.ONE_LINK] in results
    assert SlideImage.objects.get() in results


@pytest.mark.django_db(transaction=True)
def test_two_people_removing_one_link_write_one_removal(add, histotechnologist, case):
    image = add()
    ready = Barrier(2)

    def send(reason):
        try:
            ready.wait(10)
            services.remove_image(
                actor=histotechnologist, case_id=case.pk, image_id=image.pk, reason=reason
            )
            return reason
        except ValidationError as exc:
            return exc.messages
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, ["First", "Second"]))
    assert [services.ALREADY_REMOVED] in results
    image.refresh_from_db()
    assert image.removal_reason in results
    assert AuditEvent.objects.filter(action="slide_image.removed").count() == 1


@pytest.mark.django_db(transaction=True)
def test_the_rules_are_not_unapplied_while_a_link_is_recorded(add):
    add()
    rules = import_module("external_systems.migrations.0002_database_rules")
    with pytest.raises(IntegrityError, match="image links are recorded"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(rules.REVERSE)
