"""Case predicates for work already scoped to its reader.

All are confined to the accession-time workflow. Keep open/closed scope,
holds and other stages with their existing owners. The SQL predicates share
the very same preparation rows with screening, review and original issue.
"""

from django.db.models import BooleanField, Exists, Func, OuterRef, Q

from .models import Workflow


def workflow():
    return Q(Exists(Workflow.objects.filter(case_id=OuterRef("pk"))))


def _reached(function):
    # The correlated workflow row keeps the per-case material test off every
    # other route, without joining a list to the case's many preparations.
    return Q(
        Exists(
            Workflow.objects.filter(
                Func("case_id", function=function, output_field=BooleanField()),
                case_id=OuterRef("pk"),
            )
        )
    )


def in_histology():
    """At least one remaining preparation, even before there is a slide of a block."""
    return _reached("cytology_screen_started")


def pending_screening():
    """Any active preparation with no current coverage, including blocked work."""
    return _reached("cytology_screen_pending")


def material_complete():
    """Physical completion alone, including any replacements still owed."""
    return _reached("cytology_screen_complete")


def screenings_current():
    """Physical completion and every active preparation screened."""
    return _reached("cytology_screen_current")


def ready_for_review():
    """Screenings current and no open return to histology."""
    return _reached("cytology_screen_ready")


def screening_work(case_id):
    """Every append advances sign-out and handoff evidence, even a correction undone."""
    from .models import PartRecord, Screening

    return (
        PartRecord.objects.filter(case_id=case_id).count()
        + Screening.objects.filter(case_id=case_id).count()
    )
