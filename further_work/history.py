"""Append evidence while holding the case and order. Audit only references and reasons."""

from django.db.models import Max

from core.audit import record_event

from .models import Event, EventKind, Kind


def record_order(actor, order):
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


def append(actor, order, kind, *, patient_id, **fields):
    latest = Event.objects.filter(order=order).aggregate(sequence=Max("sequence"))["sequence"]
    event = Event.objects.create(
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
