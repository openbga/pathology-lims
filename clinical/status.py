"""When a clinical case is ready to be reported: the clinical share of Ready for review
(histology.status), read with the case's status everywhere.

Every specimen that is not rejected has had a test ordered on it, at least one of those orders
stands, and the latest result of every order that stands is reviewed. A correction, a new order or
a cancellation can take a case out of Ready for review again. An open requisition hold does not:
it stops the signature (reports.rules), as it does for any other case."""

from django.db.models import Exists, OuterRef, Q, Subquery

from catalog.models import CaseKind


def _standing(case):
    """The orders of the case not cancelled, on specimens not rejected."""
    from .models import ClinicalOrder

    return ClinicalOrder.objects.filter(
        part__case_id=case, part__rejection__isnull=True, cancelled_at__isnull=True
    )


def _unreviewed(case):
    """Those with no result yet, or whose latest result nobody has reviewed."""
    from .models import ClinicalResult

    latest = ClinicalResult.objects.filter(order=OuterRef("pk")).order_by("-sequence")
    return (
        _standing(case)
        .annotate(latest_review=Subquery(latest.values("review")[:1]))
        .filter(latest_review__isnull=True)
    )


def ready_for_review():
    from cases.models import Part

    from .models import ClinicalOrder

    case = OuterRef("pk")
    untested = Part.objects.filter(case_id=case, rejection__isnull=True).exclude(
        Exists(ClinicalOrder.objects.filter(part=OuterRef("pk")))
    )
    return (
        Q(case_type__kind=CaseKind.CLINICAL)
        & Q(Exists(_standing(case)))
        & ~Q(Exists(_unreviewed(case)))
        & ~Q(Exists(untested))
    )
