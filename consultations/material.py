"""Material predicates for a reader's scoped cases and already locked parts."""

from django.core.exceptions import ValidationError
from django.db.models import BooleanField, Exists, Func, OuterRef, Q

from .models import Consultation


def workflow():
    """Only the route fixed at accession, independent of later case type edits."""
    return Q(Exists(Consultation.objects.filter(case_id=OuterRef("pk"))))


def in_histology():
    """A logical group needs no grossing, even when its slides need local work."""
    from cases.models import Part

    active = Part.objects.filter(case_id=OuterRef("pk"), rejection=None)
    waiting = active.filter(containers__isnull=False, grossing=None)
    return workflow() & Q(Exists(active)) & ~Q(Exists(waiting))


def material_complete():
    """The same per-part check used for orders, handoffs and original issue."""
    return Q(
        Exists(
            Consultation.objects.filter(
                Func(
                    "case_id",
                    function="consultations_material_complete",
                    output_field=BooleanField(),
                ),
                case_id=OuterRef("pk"),
            )
        )
    )


def require_container(part_id):
    """The caller has locked the part and checked its case and rejection status."""
    from cases.models import Part

    if Part.objects.filter(pk=part_id, containers=None).exists():
        raise ValidationError("This group has no tissue container.", code="group")
