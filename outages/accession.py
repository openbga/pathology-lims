"""Accessioning a case from a paper receipt. cases.services.accession_receipt calls `hold` and
`record` in its own transaction. `hold` locks the receipt, so two people who accession the same
receipt at once give one case: the second waits, then is refused with the first one's number. The
case takes who received the specimens and when from the paper log."""

from django.core.exceptions import ValidationError

from .models import ChangeKind, Outcome
from .services import change, locked_receipt, match_label, matched_to

TAKEN = "Paper receipt {number} is already {outcome}. Nothing was saved."
RECEIVER_LEFT = (
    "The person who received these specimens no longer has a laboratory role, which outside "
    "material requires. Ask an administrator to restore the role before you accession it."
)
DIFFERS = "Paper receipt {number} changed. Start again from the receipt."


def hold(receipt_id, *, received_by, received_at):
    """The unmatched receipt, locked with its open list. The case records the receiver (an id) and
    the time the receipt gives."""
    receipt = locked_receipt(receipt_id)
    if receipt.outcome != Outcome.UNMATCHED:
        raise ValidationError(TAKEN.format(number=receipt.number, outcome=match_label(receipt)))
    if (receipt.received_by_id, receipt.received_at) != (received_by, received_at):
        raise ValidationError(DIFFERS.format(number=receipt.number))
    return receipt


def record(actor, case, receipt):
    return change(actor, receipt, ChangeKind.ACCESSIONED, **matched_to(case.pk))
