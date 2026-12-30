"""Whether a block or slide is on loan or was disposed of, for the steps that need it afterwards:
send-outs, orders for further work and consultation returns.

Conditions on already authorized material, as in referrals.guards. A writer rechecks them after it
has locked the item, which a loan and a disposal lock FOR UPDATE (archive.loans, archive.disposals).
Migration 0007's triggers refuse the same conflicts. A disposal that is only authorized leaves its
items free. The pages say On loan or Disposed of, never the borrower, the requester or the purpose.
"""

from django.db.models import Exists, OuterRef, Q

from stations.models import Kind

from .models import DisposalItem, LoanItem

ON_LOAN = "On loan"
DISPOSED = "Disposed of"


def _lent():
    return LoanItem.objects.filter(returned_at__isnull=True)


def _disposed():
    return DisposalItem.objects.filter(released=False, disposal__recorded_at__isnull=False)


def is_on_loan(kind, field="pk"):
    """A condition on a scoped queryset whose `field` is the key of a block or slide."""
    return Exists(_lent().filter(**{f"{kind}_id": OuterRef(field)}))


def is_disposed(kind, field="pk"):
    return Exists(_disposed().filter(**{f"{kind}_id": OuterRef(field)}))


def is_gone(kind, field="pk"):
    return is_on_loan(kind, field) | is_disposed(kind, field)


def gone(blocks, slides):
    """{(kind, pk): On loan or Disposed of} for those of these block and slide ids."""
    if not blocks and not slides:
        return {}
    chosen = Q(block_id__in=blocks) | Q(slide_id__in=slides)
    return {
        (Kind.BLOCK, block) if block else (Kind.SLIDE, slide): label
        for rows, label in ((_lent(), ON_LOAN), (_disposed(), DISPOSED))
        for block, slide in rows.filter(chosen).values_list("block_id", "slide_id")
    }
