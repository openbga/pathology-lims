"""Keeping the register of external systems, linking a slide to its image in one of them, and
recording the numbers they give a case.

Who: administrators keep the register; the staff who cut, stain and check slides add and remove
image links (external_systems.permissions); the staff who accession cases add and remove a case's
identifiers (cases.permissions). Each is checked before anything is locked and again on the account
as the change holds it. Order: the acting account, then the case FOR SHARE, so a cancellation
waits, then the link or identifier, then the external system and the identifier scheme FOR SHARE,
so a change of either or its retirement waits. The database keeps one link in force for a slide.

Neither is part of the report: they can be added and removed after sign-out, but not on a
cancelled case. Each change writes its audit event in the same transaction. The event names the
slide or case and the system, never the image address or the identifier, which another system wrote
and which stay on the record itself.
"""

import unicodedata

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.models import Case
from cases.permissions import require_accessioner
from cases.selectors import readable_cases
from catalog.services import _expected_revision, _text, _whole, _writable
from clients.models import NO_LETTER_OR_DIGIT, IdentifierScheme, identifier_key
from core.audit import record_event, snapshot
from histology.models import Slide, slide_label
from jobs.locks import share_lock

from .addresses import check_address, check_system_address, host_address, same_host
from .models import (
    ALREADY_RECORDED,
    IDENTIFIER_MAX,
    NAME_MAX,
    NAME_TAKEN,
    ONE_LINK,
    REASON_MAX,
    CaseIdentifier,
    ExternalSystem,
    SlideImage,
)
from .permissions import require_keeper, require_linker

SYSTEM_MISSING = "Choose an external system from the list."
SYSTEM_INACTIVE = "Choose an active external system."
CHANGED = "This external system changed. Reload it and review it before saving again."
NO_CHANGE = "Change at least one detail before saving."
SLIDE_MISSING = "Choose a slide of a case you may open."
IMAGE_MISSING = "Choose an image link of this case."
WRONG_HOST = "Give an address on {system}'s own host. It starts with {address}."
ALREADY_REMOVED = "This image link was removed already. Nothing was changed."
CASE_MISSING = "Choose a case you may open."
SCHEME_NOT_OFFERED = "Choose an active identifier scheme for cases."
IDENTIFIER_MISSING = "Choose an identifier of this case."
IDENTIFIER_REMOVED = "This identifier was removed already. Nothing was changed."
INVISIBLE = "Remove the line breaks, control characters and invisible characters."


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


def _held_system(system_id):
    """The active external system, held FOR SHARE."""
    share_lock(ExternalSystem, [_id(system_id, {"system": SYSTEM_MISSING})])
    system = ExternalSystem.objects.filter(pk=system_id).first()
    if system is None:
        raise ValidationError({"system": SYSTEM_MISSING})
    if not system.is_active:
        raise ValidationError({"system": SYSTEM_INACTIVE})
    return system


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
    system = _held_system(system_id)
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


# --- Identifiers of a case ----------------------------------------------------------------------


@sensitive_variables()
def _identifier(value):
    """The identifier as written, without the spaces around it."""
    value = _text("value", value).strip()
    if any(unicodedata.category(letter)[0] == "C" or letter in "\u2028\u2029" for letter in value):
        raise ValidationError({"value": INVISIBLE})
    if not identifier_key(value):
        raise ValidationError({"value": NO_LETTER_OR_DIGIT})
    if len(value) > IDENTIFIER_MAX:
        raise ValidationError({"value": f"Keep the identifier to {IDENTIFIER_MAX} characters."})
    return value


def _hold_case(current, case_id):
    """Hold case `case_id` FOR SHARE; refuse one that is cancelled or the account may not open."""
    share_lock(Case, [_id(case_id, CASE_MISSING)])
    # A fresh statement after the lock sees a cancellation just committed.
    if not readable_cases(current).filter(pk=case_id).exists():
        raise ValidationError(CASE_MISSING)


def _identifier_facts(identifier):
    return {
        "case": identifier.case_id,
        "system": identifier.system_id,
        "system_name": identifier.system.name,
        "scheme": identifier.scheme_id,
        "scheme_name": identifier.scheme.name,
    }


@sensitive_variables()
@transaction.atomic
def add_identifier(*, actor, case_id, system_id, scheme_id, value):
    """Record `value`, which the external system gave the case, under a case scheme."""
    current = _held(actor, require_accessioner)
    value = _identifier(value)
    _hold_case(current, case_id)
    system = _held_system(system_id)
    share_lock(IdentifierScheme, [_id(scheme_id, {"scheme": SCHEME_NOT_OFFERED})])
    scheme = IdentifierScheme.objects.filter(
        pk=scheme_id, kind=IdentifierScheme.Kind.CASE, is_active=True
    ).first()
    if scheme is None:
        raise ValidationError({"scheme": SCHEME_NOT_OFFERED})
    identifier = CaseIdentifier(
        case_id=case_id, system=system, scheme=scheme, value=value, added_by=current
    )
    _save(identifier, "case_identifier_in_force", {"value": ALREADY_RECORDED})
    record_event(
        actor=current,
        action="case_identifier.added",
        obj=identifier,
        after=_identifier_facts(identifier),
    )
    return identifier


@transaction.atomic
def remove_identifier(*, actor, case_id, identifier_id, reason):
    """Remove the identifier with a reason. It stays in the case's identifier history."""
    current = _held(actor, require_accessioner)
    reason = _reason(reason)
    _hold_case(current, case_id)
    identifier = (
        CaseIdentifier.objects.select_for_update(of=("self",))
        .select_related("system", "scheme")
        .filter(pk=_id(identifier_id, IDENTIFIER_MISSING), case_id=case_id)
        .first()
    )
    if identifier is None:
        raise ValidationError(IDENTIFIER_MISSING)
    if identifier.removed_at is not None:
        raise ValidationError(IDENTIFIER_REMOVED)
    identifier.removed_at = max(timezone.now(), identifier.added_at)
    identifier.removed_by = current
    identifier.removal_reason = reason
    identifier.save(update_fields=["removed_at", "removed_by", "removal_reason"])
    record_event(
        actor=current,
        action="case_identifier.removed",
        obj=identifier,
        before=_identifier_facts(identifier),
        after={"removed": True},
        reason=reason,
    )
    return identifier
