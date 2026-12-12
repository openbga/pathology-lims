"""The case stages this app adds (cases.status), after Accessioned: At grossing once a part is
grossed while others are not yet, In histology once every part has its grossing record (the blocks
go on to have slides cut, stained and checked), and Ready for review once its slides are complete
and it is not sent back.

Rejected parts and their earlier work stay in history and never advance or delay these
stages. At least one remaining part must be grossed. A hold is separate from stage.
A case's slides are complete when every remaining part is grossed, every active block has a
slide, every slide but an unstained one is checked or rejected, and every slide rejected to be cut
again has been cut again. An unstained slide is kept in histology and is not one of the slides
the pathologist reviews; a case whose parts were all examined grossly only has no slide to wait
for. A case sent back to histology (histology.models.SendBack) stays in histology, whatever its
slides, until histology marks it ready again.

Each condition is a Q on Case worked out from the rows themselves (Exists), so a list filters and
sorts on the status without reading slides one by one. The helpers below give the same rows to the
queues and to histology.checking, which decides under the case lock from the same conditions.
"""

from django.db.models import Exists, OuterRef, Q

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
        case_id=OuterRef("pk"), grossing__isnull=True, rejection__isnull=True
    )


def grossed_parts():
    from cases.models import Part

    return Part.objects.filter(
        case_id=OuterRef("pk"), grossing__isnull=False, rejection__isnull=True
    )


def at_grossing():
    return Q(Exists(grossed_parts())) & Q(Exists(not_grossed_parts()))


def in_histology():
    return Q(Exists(grossed_parts())) & ~Q(Exists(not_grossed_parts()))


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
    from .models import SlideKind

    return Q(part__rejection__isnull=True, stained_at__isnull=True, rejected_at__isnull=True) & ~Q(
        kind=SlideKind.UNSTAINED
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


def slides_complete():
    """On Case: every part grossed and the slides complete (the module docstring)."""
    return in_histology() & ~Q(Exists(blocks_without_slides())) & ~Q(Exists(not_reviewable()))


def ready_for_review():
    return slides_complete() & ~Q(Exists(open_send_backs()))


def register():
    from cases.status import register_stage

    register_stage(AT_GROSSING, AT_GROSSING_LABEL, at_grossing())
    register_stage(IN_HISTOLOGY, IN_HISTOLOGY_LABEL, in_histology())
    register_stage(READY_FOR_REVIEW, READY_FOR_REVIEW_LABEL, ready_for_review())
