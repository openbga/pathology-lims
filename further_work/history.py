"""Append evidence while holding the case and order. Audit only references and reasons."""

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Max

from core.audit import record_event

from .models import Event, EventKind, Kind, Order


def _insert(model, **fields):
    """Let a clock refusal roll back the caller's whole transaction, including slide work.
    A new output must share its slide's transaction ID, so do not add a savepoint here."""
    try:
        return model.objects.create(**fields)
    except IntegrityError as exc:
        diag = getattr(exc.__cause__, "diag", None)
        if getattr(diag, "constraint_name", None) != "further_work_time":
            raise
        raise ValidationError(
            "The server clock is behind the recorded work. Try again later.", code="time_order"
        ) from None


def record_order(actor, **fields):
    order = _insert(Order, ordered_by=actor, **fields)
    record_event(
        actor=actor,
        action="further_work.ordered",
        obj=order,
        after={
            "case": order.case_id,
            "sequence": order.sequence,
            "kind": order.kind,
            "part": order.part_id,
            "block": order.block_id,
            "slide": order.slide_id,
            "revision": order.stain_revision_id,
            "target": order.target_id,
            "assignment": order.assignment_id,
            "replaces": order.replaces_id,
        },
        reason=order.reason,
    )
    return order


def append(actor, order, kind, *, patient_id, **fields):
    latest = Event.objects.filter(order=order).aggregate(sequence=Max("sequence"))["sequence"]
    event = _insert(
        Event,
        actor=actor,
        order=order,
        sequence=(latest or 0) + 1,
        kind=kind,
        patient_id=patient_id,
        **fields,
    )
    record_event(
        actor=actor,
        action=f"further_work.{kind}",
        obj=event,
        after={
            "order": order.pk,
            "sequence": event.sequence,
            "slide": event.slide_id,
            "output_number": event.output_number,
            "run": event.run_id,
        },
        reason=event.reason,
    )
    return event


def output(actor, order, *, patient_id, **fields):
    made = append(actor, order, EventKind.OUTPUT, patient_id=patient_id, **fields)
    if order.kind == Kind.UNSTAINED:
        append(
            actor,
            order,
            EventKind.COMPLETED,
            patient_id=patient_id,
            slide_id=made.slide_id,
            output_number=made.output_number,
        )
    return made
