"""Append marker results and reasons under the case lock.

A slide can belong to one order or none. After sign-out only the unreported
completion of the selected order is editable. Neither path changes the work
itself. A fresh review after reassignment or a replacement report takes effect
under the same locks as the corresponding diagnosis or addendum.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases.selectors import readable_cases
from cases.services import lock_case_parts
from catalog.services import hold_marker_choice
from core.audit import record_event
from core.concurrency import at_read_committed
from core.signoffs import name_of
from custody.material import valid_id
from further_work.models import Event, EventKind, Order
from histology.checking import histology_work
from histology.models import Block, Slide
from jobs.locks import share_lock
from reports.models import Report
from reports.stage import SIGNED_OUT
from requisitions.status import require_material

from . import marker_selectors as selectors
from .marker_values import validate_reason, validate_values
from .models import Assignment, MarkerResultRevision
from .permissions import can_take

CHANGED = "The case or its work changed. Review the current output before recording a result."


def _changed():
    raise ValidationError(CHANGED, code="changed")


def _hold_choice(user, case_id, slide_id, completion_id, choice_id):
    """Only a retained choice can predate a catalog edit. Recheck the head under lock."""
    if choice_id is None:
        return
    if not valid_id(choice_id):
        _changed()
    prior = MarkerResultRevision.objects.filter(
        case_id=case_id, case_id__in=readable_cases(user), slide_id=slide_id, successor=None
    )
    if completion_id is not None:
        prior = prior.filter(completion_id=completion_id, completion__issued_version=None)
    held = prior.values_list("choice_revision_id", flat=True).first()
    hold_marker_choice(choice_id, current=held)


def _lock(user, case_id, slide_id, completion_id):
    signed = completion_id is not None
    scope = readable_cases(user).filter(pk=case_id)
    if signed:
        source = (
            Order.objects.filter(case_id__in=scope, events__pk=completion_id, target__isnull=False)
            .values_list("pk", "part_id", "block_id", "slide_id", "slide__block_id")
            .first()
        )
        if not source:
            _changed()
        order_id, part_id, block, material, slide_block = source
        block = block or slide_block
    else:
        source = (
            Slide.objects.filter(pk=slide_id, part__case_id__in=scope)
            .values_list("part_id", "block_id")
            .first()
        )
        if not source:
            _changed()
        part_id, block = source
        material = slide_id
    try:
        case, _ = lock_case_parts(
            actor=user, case_id=case_id, part_ids=[part_id], open_only=not signed
        )
        require_material(case.pk, [part_id])
    except ValidationError:
        _changed()
    if (case.status == SIGNED_OUT) != signed:
        _changed()
    share_lock(Block, [block])
    share_lock(Slide, [material])
    if not signed:
        order_id = (
            Event.objects.filter(slide_id=slide_id, kind=EventKind.OUTPUT)
            .values_list("order_id", flat=True)
            .first()
        )
    if order_id is not None:
        Order.objects.select_for_update().only("pk").get(pk=order_id, case_id=case.pk)
    # Photograph withdrawals can change this count without taking the case.
    # Hold them before assignment and report rows, as in cases.services.
    work = histology_work(case.pk, lock=True)
    if signed:
        Report.objects.select_for_update().only("pk").get(case_id=case.pk)
    else:
        owner = (
            Assignment.objects.filter(case_id=case.pk)
            .select_for_update()
            .order_by("-sequence")
            .values_list("pathologist_id", flat=True)
            .first()
        )
        if owner != user.pk:
            raise PermissionDenied("Only the assigned pathologist records results on this case.")
    return work


@sensitive_variables()
def _append(user, page, case, source, previous, withdrawn, reason, values):
    latest = MarkerResultRevision.objects.filter(case_id=case.pk).aggregate(
        seq=Max("case_sequence")
    )
    row = page.row
    # A caller may have set all constraints immediate. Defer only this pair,
    # then check the exact audit row before returning from this savepoint.
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS signout_marker_audited DEFERRED")
    result = MarkerResultRevision.objects.create(
        case_id=case.pk,
        case_sequence=(latest["seq"] or 0) + 1,
        case_revision=case.revision,
        part_id=row.part_id,
        part_revision=source.part_revision,
        patient_id=case.patient_id,
        slide_id=row.slide_id,
        completion_id=row.completion_id,
        assignment_id=case.assignment_id if row.slide_id else None,
        target_id=page.target_id,
        output=row.output,
        stain_revision_id=source.stain_revision_id,
        previous_id=previous.pk if previous else None,
        number=previous.number + 1 if previous else 1,
        recorded_by=user,
        recorder=name_of(user),
        withdrawn=withdrawn,
        reason=reason,
        **values,
    )
    action = (
        "marker.withdrawn" if withdrawn else "marker.changed" if previous else "marker.recorded"
    )
    record_event(
        actor=user,
        action=action,
        obj=result,
        after={
            "case": case.pk,
            "part": result.part_id,
            "slide": result.slide_id,
            "completion": result.completion_id,
            "assignment": result.assignment_id,
            "target": result.target_id,
            "stain_revision": result.stain_revision_id,
            "case_sequence": result.case_sequence,
            "number": result.number,
            "previous": result.previous_id,
            "withdrawn": withdrawn,
            "choice_revision": result.choice_revision_id,
            "narrative": result.narrative,
            "intensity": result.intensity,
            "intensity_unit": result.intensity_unit,
            "proportion": result.proportion,
            "proportion_unit": result.proportion_unit,
        },
        reason=reason,
    )
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS signout_marker_audited IMMEDIATE")
        cursor.execute("SET CONSTRAINTS signout_marker_audited DEFERRED")
    return result


@transaction.atomic
@sensitive_variables()
def _change(actor, case_id, token, slide_id, completion_id, reason, *, withdrawn, **data):
    if not at_read_committed():
        raise ValidationError("Marker results require READ COMMITTED isolation.")
    user = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if user is None or not can_take(user):
        raise PermissionDenied
    if completion_id is not None:
        from reports.services import can_add_addendum

        if not can_add_addendum(user):
            raise PermissionDenied
    if (
        not valid_id(case_id)
        or not selectors._valid_request(slide_id, completion_id)
        or not isinstance(token, str)
        or len(token) != 64
        or not token.isascii()
    ):
        _changed()
    choice_id = data.get("choice_revision_id")
    _hold_choice(user, case_id, slide_id, completion_id, choice_id)
    work = _lock(user, case_id, slide_id, completion_id)
    review = selectors._review(user, case_id, slide_id, completion_id, locked_work=work)
    if review is None:
        _changed()
    page, case, source = review
    if not constant_time_compare(page.token, token) or (
        choice_id is not None and choice_id not in {choice.pk for choice in page.choices}
    ):
        _changed()
    previous = page.row.history[0] if page.row.history else None
    reason = validate_reason(reason, required=previous is not None)
    if withdrawn:
        if page.row.current is None:
            _changed()
        values = {}
    else:
        values = validate_values(**data)
        if page.row.current and all(getattr(previous, k) == v for k, v in values.items()):
            raise ValidationError("The marker result is unchanged.", code="unchanged")
    try:
        return _append(user, page, case, source, previous, withdrawn, reason, values)
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if constraint == "marker_time":
            raise ValidationError(
                "The server clock is behind the recorded work. Try again later.", code="time_order"
            ) from None
        if constraint == "signout_marker_valid":
            _changed()
        raise


@sensitive_variables()
def save_result(*, actor, case_id, token, slide_id=None, completion_id=None, reason="", **values):
    """Enter a result, or correct a previous entry with a reason."""
    return _change(
        actor, case_id, token, slide_id, completion_id, reason, withdrawn=False, **values
    )


@sensitive_variables()
def withdraw_result(*, actor, case_id, token, reason, slide_id=None, completion_id=None):
    """Remove this result from the draft while retaining its attributed history."""
    return _change(actor, case_id, token, slide_id, completion_id, reason, withdrawn=True)
