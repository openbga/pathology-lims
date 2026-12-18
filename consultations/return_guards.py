"""Conditions on already authorized material. Writers must own the case lock.

Only the exact physical receipt leaves. Its siblings and local descendants
retain their own availability, even when they share an identifier prefix.
"""

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q

from stations.models import Kind

RETURNED = "Returned to the referring laboratory"
UNAVAILABLE = "This item has been returned to the referring laboratory."


def effective():
    from .return_models import ReturnAction, ReturnLine

    return ReturnLine.objects.exclude(batch__revisions__action=ReturnAction.VOIDED)


def due():
    from .models import ReceiptLine

    return ReceiptLine.objects.filter(~Exists(effective().filter(receipt_id=OuterRef("pk"))))


def has_owed(field="pk"):
    """For an authorized case list, including closed cases."""
    return Exists(due().filter(consultation_id=OuterRef(field)))


def _item(kind, value):
    if kind == Kind.PART:
        return Q(kind="tissue", part_id=value)
    if kind == Kind.BLOCK:
        return Q(block_id=value)
    if kind == Kind.SLIDE:
        return Q(slide_id=value)
    raise ValueError("Choose a part, block or slide.")


def is_received(kind, field="pk"):
    from .models import ReceiptLine

    return Exists(ReceiptLine.objects.filter(_item(kind, OuterRef(field))))


def is_returned(kind, field="pk"):
    from .models import ReceiptLine

    return Exists(
        ReceiptLine.objects.filter(
            _item(kind, OuterRef(field)), Exists(effective().filter(receipt_id=OuterRef("pk")))
        )
    )


def require_available(*, blocks=(), slides=(), parts=()):
    if (
        effective()
        .filter(
            Q(receipt__block_id__in=blocks)
            | Q(receipt__slide_id__in=slides)
            | Q(receipt__kind="tissue", receipt__part_id__in=parts)
        )
        .exists()
    ):
        raise ValidationError(UNAVAILABLE, code="returned")


def custody_heads(events):
    """Only a void can supersede a consultation send. The correction itself is final."""
    from .return_models import ReturnLine

    return events.annotate(
        returned=Exists(ReturnLine.objects.filter(sent_id=OuterRef("pk"))),
        restored=Exists(ReturnLine.objects.filter(sent_id=OuterRef("previous_id"))),
    )
