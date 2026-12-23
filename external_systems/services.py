"""Keeping the register of external systems, and linking a slide to its image in one of them.

Who: administrators keep the register; the staff who cut, stain and check slides add and remove
image links (external_systems.permissions). Each is checked before anything is locked and again on
the account as the change holds it. Order: the acting account, then the case FOR SHARE, so a
cancellation waits, then the link, then the external system FOR SHARE, so a change of its address
or its retirement waits. The database keeps one link in force for a slide.

An image link is no part of the report: it can be added and removed after sign-out, but not on a
cancelled case. Each change writes its audit event in the same transaction. The event names the
slide, the system and the link, never the address, which another system wrote and which stays on
the link itself.
"""

import unicodedata

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.acting import hold_actor
from cases.models import Case
from cases.selectors import readable_cases
from catalog.services import _expected_revision, _text, _whole, _writable
from core.audit import record_event, snapshot
from histology.models import Slide, slide_label
from jobs.locks import share_lock

from .addresses import check_address, check_system_address, host_address, same_host
from .models import NAME_MAX, NAME_TAKEN, ONE_LINK, REASON_MAX, ExternalSystem, SlideImage
from .permissions import require_keeper, require_linker

SYSTEM_MISSING = "Choose an external system from the list."
SYSTEM_INACTIVE = "Choose an active external system."
CHANGED = "This external system changed. Reload it and review it before saving again."
NO_CHANGE = "Change at least one detail before saving."
SLIDE_MISSING = "Choose a slide of a case you may open."
IMAGE_MISSING = "Choose an image link of this case."
WRONG_HOST = "Give an address on {system}'s own host. It starts with {address}."
ALREADY_REMOVED = "This image link was removed already. Nothing was changed."


def _held(actor, require):
    """The acting account's reading, held until the transaction ends."""
    require(actor)
    _writable()
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require(current)
    return current


def _id(value, message):
    if not _whole(value) or not 0 < value < 2**63:
        raise ValidationError(message)
    return value


def _reason(value):
    value = _text("reason", value).strip()
    if not value:
        raise ValidationError({"reason": "A reason is required."})
    if len(value) > REASON_MAX:
        raise ValidationError({"reason": f"Keep the reason to {REASON_MAX:,} characters."})
    return value


def _address(value, check):
    try:
        return check(_text("address", value))
    except ValidationError as exc:
        if hasattr(exc, "error_dict"):
            raise
        raise ValidationError({"address": exc.messages}) from exc


def _details(name, address):
    # Zero-width and other format characters are dropped, so they cannot make a twin name.
    name = "".join(letter for letter in _text("name", name) if unicodedata.category(letter) != "Cf")
    name = " ".join(name.split())
    if not name:
        raise ValidationError({"name": "Give the system a name."})
    if len(name) > NAME_MAX:
        raise ValidationError({"name": f"Keep the name to {NAME_MAX} characters."})
    return name, _address(address, check_system_address)


def _save(obj, constraint, message):
    """Save; a row another change wrote meanwhile is refused with its own message."""
    try:
        with transaction.atomic():
            obj.save()
    except IntegrityError as exc:
        if getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None) != constraint:
            raise
        raise ValidationError(message) from exc


def _save_system(system):
    _save(system, "external_system_active_name", {"name": NAME_TAKEN})


@transaction.atomic
def create_system(*, actor, name, address):
    current = _held(actor, require_keeper)
    name, address = _details(name, address)
    system = ExternalSystem(name=name, address=address)
    _save_system(system)
    record_event(
        actor=current, action="external_system.created", obj=system, after=snapshot(system)
    )
    return system


@transaction.atomic
def update_system(*, actor, system_id, expected_revision, name, address, is_active, reason):
    """Correct a system's name or address, or retire or restore it. Its image links stay as they
    are: they open only while it is active and they are on its host."""
    current = _held(actor, require_keeper)
    name, address = _details(name, address)
    if not isinstance(is_active, bool):
        raise ValidationError({"is_active": "Give yes or no."})
    reason = _reason(reason)
    expected_revision = _expected_revision(expected_revision)
    system = (
        ExternalSystem.objects.select_for_update().filter(pk=_id(system_id, SYSTEM_MISSING)).first()
    )
    if system is None:
        raise ValidationError(SYSTEM_MISSING)
    if system.revision != expected_revision:
        raise ValidationError(CHANGED)
    before = snapshot(system)
    system.name, system.address, system.is_active = name, address, is_active
    if snapshot(system) == before:
        raise ValidationError(NO_CHANGE)
    system.revision += 1
    _save_system(system)
    record_event(
        actor=current,
        action="external_system.updated",
        obj=system,
        before=before,
        after=snapshot(system),
        reason=reason,
    )
    return system


def _held_slide(current, case_id, slide_id):
    """The slide of case `case_id`, with the case held FOR SHARE and not cancelled."""
    share_lock(Case, [_id(case_id, SLIDE_MISSING)])
    # A fresh statement after the lock sees a cancellation just committed.
    slide = (
        Slide.objects.select_related("part__case", "block")
        .filter(
            pk=_id(slide_id, SLIDE_MISSING),
            part__case_id=case_id,
            part__case__in=readable_cases(current),
        )
        .first()
    )
    if slide is None:
        raise ValidationError(SLIDE_MISSING)
    return slide


def _facts(image, slide):
    return {
        "case": slide.part.case_id,
        "slide": slide_label(
            slide.part.case.number,
            slide.part.designator,
            slide.block.number if slide.block else None,
            slide.number,
        ),
        "system": image.system_id,
        "system_name": image.system.name,
    }


@transaction.atomic
def add_image(*, actor, case_id, slide_id, system_id, address):
    """Link the slide to its image at `address` in the external system."""
    current = _held(actor, require_linker)
    address = _address(address, check_address)
    slide = _held_slide(current, case_id, slide_id)
    share_lock(ExternalSystem, [_id(system_id, {"system": SYSTEM_MISSING})])
    system = ExternalSystem.objects.filter(pk=system_id).first()
    if system is None:
        raise ValidationError({"system": SYSTEM_MISSING})
    if not system.is_active:
        raise ValidationError({"system": SYSTEM_INACTIVE})
    if not same_host(address, system.address):
        raise ValidationError(
            {"address": WRONG_HOST.format(system=system.name, address=host_address(system.address))}
        )
    image = SlideImage(slide=slide, system=system, address=address, added_by=current)
    _save(image, "slide_image_one_in_force", ONE_LINK)
    record_event(actor=current, action="slide_image.added", obj=image, after=_facts(image, slide))
    return image


@transaction.atomic
def remove_image(*, actor, case_id, image_id, reason):
    """Remove the link with a reason. It stays in the case's image history."""
    current = _held(actor, require_linker)
    reason = _reason(reason)
    slide_id = (
        SlideImage.objects.filter(pk=_id(image_id, IMAGE_MISSING))
        .values_list("slide_id", flat=True)
        .first()
    )
    if slide_id is None:
        raise ValidationError(IMAGE_MISSING)
    slide = _held_slide(current, case_id, slide_id)
    image = SlideImage.objects.select_for_update().get(pk=image_id)
    if image.removed_at is not None:
        raise ValidationError(ALREADY_REMOVED)
    image.removed_at = max(timezone.now(), image.added_at)
    image.removed_by = current
    image.removal_reason = reason
    image.save(update_fields=["removed_at", "removed_by", "removal_reason"])
    record_event(
        actor=current,
        action="slide_image.removed",
        obj=image,
        before=_facts(image, slide),
        after={"removed": True},
        reason=reason,
    )
    return image
