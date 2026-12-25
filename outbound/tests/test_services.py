"""Export targets, and sending a settled message again."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from core.models import AuditEvent
from outbound import outbox, services
from outbound.models import ExportTarget, OutboundMessage, Status

from .conftest import FOLDER

pytestmark = pytest.mark.django_db


def messages_of(caught):
    return " ".join(caught.value.messages)


def test_only_administrators_change_targets_and_resend(signed, supervisor, target):
    outbox.deliver_due()
    with pytest.raises(PermissionDenied):
        services.create_target(actor=supervisor, name="Another", folder="another")
    with pytest.raises(PermissionDenied):
        services.update_target(
            actor=supervisor,
            target_id=target.pk,
            expected_revision=1,
            name="Another",
            folder=FOLDER,
            is_active=True,
            reason="Renamed",
        )
    with pytest.raises(PermissionDenied):
        services.resend(actor=supervisor, message_id=signed.pk, reason="Lost")
    assert ExportTarget.objects.count() == OutboundMessage.objects.count() == 1


@pytest.mark.parametrize(
    "folder", ["", "../out", "a/b", ".hidden", "Upper", "a b", "x" * 61, "a\n"]
)
def test_a_folder_is_one_plain_name(administrator, folder):
    # A trailing line break is stripped; everything else that could leave the root is refused.
    if folder == "a\n":
        target = services.create_target(actor=administrator, name="One", folder=folder)
        assert target.folder == "a"
        return
    with pytest.raises(ValidationError) as caught:
        services.create_target(actor=administrator, name="One", folder=folder)
    assert set(caught.value.message_dict) == {"folder"}


def test_active_targets_share_no_name_or_folder(administrator, target, change):
    for name, folder, field in (("INTERFACE engine", "b", "name"), ("B", FOLDER, "folder")):
        with pytest.raises(ValidationError) as caught:
            services.create_target(actor=administrator, name=name, folder=folder)
        assert set(caught.value.message_dict) == {field}
    change(is_active=False)
    services.create_target(actor=administrator, name="Interface engine", folder=FOLDER)
    with pytest.raises(ValidationError):
        change(is_active=True)


def test_a_change_needs_a_reason_and_the_current_revision(target, change):
    with pytest.raises(ValidationError):
        change(name="Renamed", reason=" ")
    with pytest.raises(ValidationError) as caught:
        change(name="Renamed", expected_revision=9)
    assert messages_of(caught) == services.CHANGED
    with pytest.raises(ValidationError):
        change()
    changed = change(name="Renamed", reason="New engine")
    assert (changed.name, changed.revision) == ("Renamed", 2)
    event = AuditEvent.objects.get(action="export_target.updated")
    assert (event.before["name"], event.after["name"], event.reason) == (
        "Interface engine",
        "Renamed",
        "New engine",
    )


def test_a_resend_is_a_new_message_that_keeps_the_first(signed, administrator, root):
    with pytest.raises(ValidationError) as caught:
        services.resend(actor=administrator, message_id=signed.pk, reason="Early")
    assert messages_of(caught) == services.STILL_WAITING
    outbox.deliver_due()
    with pytest.raises(ValidationError):
        services.resend(actor=administrator, message_id=signed.pk, reason="  ")
    before = OutboundMessage.objects.filter(pk=signed.pk).values().get()

    again = services.resend(actor=administrator, message_id=signed.pk, reason="The engine lost it")

    assert (again.status, again.resends_id, again.resent_by) == (
        Status.WAITING,
        signed.pk,
        administrator,
    )
    assert (again.target_id, again.version_id) == (signed.target_id, signed.version_id)
    event = AuditEvent.objects.get(action="outbound_message.resent")
    assert (event.reason, event.after["resends"]) == ("The engine lost it", signed.pk)
    with pytest.raises(ValidationError) as caught:
        services.resend(actor=administrator, message_id=signed.pk, reason="Twice")
    assert messages_of(caught) == services.ALREADY_RESENT
    (root / FOLDER / f"{signed.version.number}.json").unlink()
    assert outbox.deliver_due() == {"messages_sent": 1}
    assert (root / FOLDER / f"{signed.version.number}.json").exists()
    assert OutboundMessage.objects.filter(pk=signed.pk).values().get() == before


def test_a_retired_target_takes_no_resend(signed, administrator, change):
    outbox.deliver_due()
    change(is_active=False)
    with pytest.raises(ValidationError) as caught:
        services.resend(actor=administrator, message_id=signed.pk, reason="Again")
    assert messages_of(caught) == services.TARGET_RETIRED
    change(is_active=True)
    services.resend(actor=administrator, message_id=signed.pk, reason="Again")
