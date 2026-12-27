"""The case stages after accession (cases.status).

Ordinarily a case reaches At grossing when partly grossed and In histology when fully grossed.
Each active block then needs a slide. Slides must be checked, set aside unstained or rejected,
with any requested replacements made. A gross examination alone can suffice.

On a consultation, only received tissue needs grossing. The consultation predicate checks
coverage within each remaining group and each received block.

Cases marked for non-gynecologic cytology at accession reach In histology with their first
active preparation. Their readiness requirements come from cytology.coverage. Gynecologic
cytology reaches In histology with an active direct slide and has no review stage yet.
A clinical case takes no tissue work: it stays at Accessioned until its results are reviewed
(clinical.status), then is Ready for review.
On every route rejected parts stay in history and holds are separate from stage. A send-back
can be resolved as soon as material is complete, but an open one prevents Ready for review.

Each condition is a Q on Case worked out from the rows themselves (Exists), so a list filters and
sorts on the status without reading slides one by one. The helpers below give the same rows to the
queues and to histology.checking, which decides under the case lock from the same conditions.
"""

from django.db.models import Exists, OuterRef, Q

from catalog.models import CaseKind
from clinical import status as clinical
from consultations import material
from cytology import coverage, gynecology

AT_GROSSING = "at_grossing"
AT_GROSSING_LABEL = "At grossing"
IN_HISTOLOGY = "in_histology"
IN_HISTOLOGY_LABEL = "In histology"
READY_FOR_REVIEW = "ready_for_review"
READY_FOR_REVIEW_LABEL = "Ready for review"


def not_grossed_parts():
    """Parts of the outer case (OuterRef("pk") on Case) without a grossing record."""
    from cases.models import Part

    return Part.objects.filter(
        case_id=OuterRef("pk"),
        grossing__isnull=True,
        rejection__isnull=True,
        containers__isnull=False,
    )


def grossed_parts():
    from cases.models import Part

    return Part.objects.filter(
        case_id=OuterRef("pk"), grossing__isnull=False, rejection__isnull=True
    )


def _routine_grossing():
    # Earlier cytology cases of either kind keep their original route. A clinical case's parts are
    # specimens for clinical tests, with nothing to gross.
    return ~coverage.workflow() & ~gynecology.workflow() & ~Q(case_type__kind=CaseKind.CLINICAL)


def awaiting_grossing(**part_filters):
    """On Case: at least one remaining part needs routine grossing."""
    return _routine_grossing() & Q(Exists(not_grossed_parts().filter(**part_filters)))


def at_grossing():
    return awaiting_grossing() & Q(Exists(grossed_parts()))


def _fully_grossed():
    return (
        _routine_grossing()
        & ~material.workflow()
        & Q(Exists(grossed_parts()))
        & ~Q(Exists(not_grossed_parts()))
    )


def _gynecology_started():
    from .models import Slide

    active = Slide.objects.filter(
        part__case_id=OuterRef("pk"),
        part__rejection__isnull=True,
        block__isnull=True,
        rejected_at__isnull=True,
    )
    return gynecology.workflow() & Q(Exists(active))


def in_histology():
    return (
        _fully_grossed() | material.in_histology() | coverage.in_histology() | _gynecology_started()
    )


# --- What a case's slides still wait for (on the outer case, OuterRef("pk") on Case) ---------


def blocks_without_slides(case=None):
    """Blocks not withdrawn with no slide cut from them, of the outer case (or of `case`)."""
    from .models import Block, Slide

    case = OuterRef("pk") if case is None else case
    return Block.objects.filter(
        part__case_id=case, part__rejection__isnull=True, withdrawn_at__isnull=True
    ).exclude(Exists(Slide.objects.filter(block_id=OuterRef("pk"))))


def waiting_for_staining():
    """Slides to stain: neither stained nor rejected, and not unstained slides."""
    return Q(
        part__rejection__isnull=True,
        stain_revision__isnull=False,
        stained_at__isnull=True,
        rejected_at__isnull=True,
    )


def waiting_for_check():
    """Slides stained, neither checked nor rejected."""
    return Q(
        part__rejection__isnull=True,
        stained_at__isnull=False,
        checked_at__isnull=True,
        rejected_at__isnull=True,
    )


def waiting_to_be_cut_again():
    """Slides rejected to be cut again that have not been cut again yet."""
    return Q(
        part__rejection__isnull=True,
        rejected_at__isnull=False,
        to_cut_again=True,
        replacement__isnull=True,
    )


def not_reviewable(case=None):
    """Slides of the outer case (or of `case`) the case still waits for: to stain, to check, or
    to cut again."""
    from .models import Slide

    case = OuterRef("pk") if case is None else case
    return Slide.objects.filter(part__case_id=case).filter(
        waiting_for_staining() | waiting_for_check() | waiting_to_be_cut_again()
    )


def open_send_backs(case=None):
    from .models import SendBack

    case = OuterRef("pk") if case is None else case
    return SendBack.objects.filter(case_id=case, resolved_at__isnull=True)


def _grossed_slides_complete():
    return _fully_grossed() & ~Q(Exists(blocks_without_slides())) & ~Q(Exists(not_reviewable()))


def slides_complete():
    """Physical completion for resolving a send-back, independent of screening."""
    return _grossed_slides_complete() | material.material_complete() | coverage.material_complete()


def ready_for_review():
    ordinary = (_grossed_slides_complete() | material.material_complete()) & ~Q(
        Exists(open_send_backs())
    )
    return ordinary | coverage.ready_for_review() | clinical.ready_for_review()


def register():
    from cases.status import register_stage

    register_stage(AT_GROSSING, AT_GROSSING_LABEL, at_grossing())
    register_stage(IN_HISTOLOGY, IN_HISTOLOGY_LABEL, in_histology())
    register_stage(READY_FOR_REVIEW, READY_FOR_REVIEW_LABEL, ready_for_review())
