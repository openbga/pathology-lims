"""Conditions for already scoped cases, in a page's reading or under the case lock."""

from django.core.exceptions import ValidationError
from django.db.models import Count, Q

from .models import Deficiency, RejectedPart


def holds(case_id):
    return Deficiency.objects.filter(case_id=case_id, holding=True, decision__isnull=True)


def rejected_parts(case_id):
    """The ids of this case's permanently rejected parts."""
    return RejectedPart.objects.filter(part__case_id=case_id).values_list("part_id", flat=True)


def issue_sequence(case_id):
    """Every issue raised or decided advances this number. Neither row can disappear."""
    counts = Deficiency.objects.filter(case_id=case_id).aggregate(
        raised=Count("pk"), decided=Count("decision")
    )
    return counts["raised"] + counts["decided"]


def require_material(case_id, part_ids, *, grossing=False):
    """Check a proposed batch before any step is taken. A hold stops grossing and blocks.
    A rejection stops all new work, including preparations made directly from parts.
    """
    if rejected_parts(case_id).filter(part_id__in=part_ids).exists():
        raise ValidationError("A rejected part takes no new work.", code="rejected")
    if grossing and holds(case_id).filter(Q(part_id__in=part_ids) | Q(part=None)).exists():
        raise ValidationError("A requisition hold prevents grossing or adding blocks.", code="held")
