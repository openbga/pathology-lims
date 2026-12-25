"""Keeping the export targets and sending a settled message again.

Who: administrators (outbound.permissions), checked before anything is locked and again on the
account as the change holds it. Order: the acting account, then the message, then its target.
Delivery takes the last two in the same order (outbound.outbox). Each change writes its audit event
in the same transaction.
"""

import re

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from catalog.services import _expected_revision, _text
from core.audit import record_event, snapshot
from external_systems.services import NO_CHANGE, _held, _id, _reason
from jobs.locks import share_lock
from reports.selectors import Damaged

from . import outbox
from .models import (
    FOLDER_MAX,
    FOLDER_PATTERN,
    FOLDER_TAKEN,
    NAME_MAX,
    NAME_TAKEN,
    ExportTarget,
    OutboundMessage,
    Status,
)
from .permissions import require_keeper

TARGET_MISSING = "Choose an export target from the list."
CHANGED = "This export target changed. Reload it and review it before saving again."
FOLDER_FORM = (
    "Use lower-case letters, digits, hyphens and underscores, starting with a letter or digit."
)
MESSAGE_MISSING = "Choose an outbound message from the list."
STILL_WAITING = "This message is still waiting to send. Resend it once it is sent or has failed."
ALREADY_RESENT = "This message was resent already. Nothing was changed."
TARGET_RETIRED = "The export target is retired. Make it active again to resend this message."
DEMONSTRATION = "Demonstration cases are not sent to other systems."
DAMAGED = (
    "The stored report does not match its checksum, so it was not queued. Tell whoever runs the "
    "server."
)
TAKEN = {
    "export_target_active_name": {"name": NAME_TAKEN},
    "export_target_active_folder": {"folder": FOLDER_TAKEN},
}


def _details(name, folder):
    name = " ".join(_text("name", name).split())
    if not name or not name.isprintable():
        raise ValidationError({"name": "Give the target a name, without invisible characters."})
    if len(name) > NAME_MAX:
        raise ValidationError({"name": f"Keep the name to {NAME_MAX} characters."})
    folder = _text("folder", folder).strip()
    if len(folder) > FOLDER_MAX or not re.fullmatch(FOLDER_PATTERN[1:-1], folder):
        raise ValidationError({"folder": f"{FOLDER_FORM} At most {FOLDER_MAX} characters."})
    return name, folder


def _save(target):
    """Save; a name or folder another change took meanwhile is refused with its own message."""
    try:
        with transaction.atomic():
            target.save()
    except IntegrityError as exc:
        name = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if name not in TAKEN:
            raise
        raise ValidationError(TAKEN[name]) from exc


@transaction.atomic
def create_target(*, actor, name, folder):
    """Add a target. The versions signed from now on are queued for it, and no earlier one."""
    current = _held(actor, require_keeper)
    name, folder = _details(name, folder)
    target = ExportTarget(name=name, folder=folder)
    _save(target)
    record_event(actor=current, action="export_target.created", obj=target, after=snapshot(target))
    return target


@transaction.atomic
def update_target(*, actor, target_id, expected_revision, name, folder, is_active, reason):
    """Correct a target, or retire or restore it. A message waiting for it goes to the folder it
    names when the message is delivered, and is Not sent if the target is retired then."""
    current = _held(actor, require_keeper)
    name, folder = _details(name, folder)
    if not isinstance(is_active, bool):
        raise ValidationError({"is_active": "Give yes or no."})
    reason = _reason(reason)
    expected_revision = _expected_revision(expected_revision)
    # No key update: a signature that queues a message refers to the row and never waits here.
    target = (
        ExportTarget.objects.select_for_update(no_key=True)
        .filter(pk=_id(target_id, TARGET_MISSING))
        .first()
    )
    if target is None:
        raise ValidationError(TARGET_MISSING)
    if target.revision != expected_revision:
        raise ValidationError(CHANGED)
    before = snapshot(target)
    target.name, target.folder, target.is_active = name, folder, is_active
    if snapshot(target) == before:
        raise ValidationError(NO_CHANGE)
    target.revision += 1
    _save(target)
    record_event(
        actor=current,
        action="export_target.updated",
        obj=target,
        before=before,
        after=snapshot(target),
        reason=reason,
    )
    return target


def refusal(message):
    """Why the message cannot be sent again as it now stands, or None."""
    if OutboundMessage.objects.filter(resends=message).exists():
        return ALREADY_RESENT
    if message.status == Status.WAITING:
        return STILL_WAITING
    if not message.target.is_active:
        return TARGET_RETIRED
    if outbox.held_back(message.version_id):
        return DEMONSTRATION
    return None


@transaction.atomic
def resend(*, actor, message_id, reason):
    """Queue the settled message's version for its target again, with a reason. The message stays
    as it is and the new one names it."""
    current = _held(actor, require_keeper)
    reason = _reason(reason)
    message = (
        OutboundMessage.objects.select_for_update()
        .filter(pk=_id(message_id, MESSAGE_MISSING))
        .first()
    )
    if message is None:
        raise ValidationError(MESSAGE_MISSING)
    # New statements after each lock: what is committed.
    share_lock(ExportTarget, [message.target_id])
    if refused := refusal(message):
        raise ValidationError(refused)
    target = message.target
    try:
        again = outbox.queue(
            target,
            message.version_id,
            resends=message,
            resent_by=current,
            resend_reason=reason,
        )
    except Damaged:
        raise ValidationError(DAMAGED) from None
    record_event(
        actor=current,
        action="outbound_message.resent",
        obj=again,
        after={"resends": message.pk, "target": target.pk, "version": again.version.number},
        reason=reason,
    )
    return again
