"""Availability of already authorized material. Writers recheck under the case lock.

Only the item recorded on the line is out. Its part, other items on that part and
ordinary outside transfers stay independent. A reporting cancellation is not a return.
"""

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q

from stations.models import Kind

from .models import DispatchLine

OUT = "Out on a send-out"
RETURN_FIRST = "An item is out on a send-out. Record its return before continuing."


def outstanding():
    # Station identifiers import microtomy during model loading. Wait for the
    # custody and report models before importing their page selectors.
    from . import dispatch_selectors

    return dispatch_selectors.outstanding()


def is_out(kind, field="pk"):
    """A condition on a scoped queryset, also suitable for annotating a whole roster."""
    return Exists(outstanding().filter(kind=kind, item_id=OuterRef(field)))


def blocks_out(block_ids):
    """Registered withdrawal check for the caller's scoped blocks."""
    return (
        outstanding()
        .filter(kind=Kind.BLOCK, item_id__in=block_ids)
        .values_list("item_id", flat=True)
    )


def require_internal(*, blocks=(), slides=()):
    if (
        outstanding()
        .filter(Q(kind=Kind.BLOCK, item_id__in=blocks) | Q(kind=Kind.SLIDE, item_id__in=slides))
        .exists()
    ):
        raise ValidationError(RETURN_FIRST, code="out")


def require_returns(case_id, *, part_ids=None):
    """An affected part must remain open for return, even after a reporting cancellation."""
    lines = outstanding().filter(dispatch__case_id=case_id)
    if part_ids is not None:
        lines = lines.filter(part_id__in=part_ids)
    if lines.exists():
        raise ValidationError(RETURN_FIRST, code="out")


def custody_heads(events):
    """The first successor of a linked send is its permanent return or void correction."""
    return events.annotate(
        out=Exists(outstanding().filter(sent_id=OuterRef("pk"))),
        resolved=Exists(DispatchLine.objects.filter(sent_id=OuterRef("previous_id"))),
    )
