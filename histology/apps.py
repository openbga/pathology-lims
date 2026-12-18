from django.apps import AppConfig


class HistologyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "histology"
    verbose_name = "Histology"

    def ready(self):
        from attachments import owners

        from . import status
        from .permissions import can_gross
        from .usage import register_block_use

        # A block with a slide cut from it is in use: it cannot be withdrawn.
        register_block_use(_blocks_with_slides)

        # The shared At grossing, In histology and Ready for review stages.
        status.register()

        # The histology bench's figures on the dashboards of the roles that work it.
        from .dashboard import register_figures

        register_figures()

        # Links from a case's page to its histology pages, for every staff role that reads the
        # case (each page checks its own permissions). Both cytology routes show the slide
        # pages immediately. Gynecologic cytology has no grossing step.
        # A pathologist reaches a ready case's Send back to
        # histology from there.
        from cases.actions import register_case_action

        register_case_action("histology:case", "Grossing", visible_to=_show_grossing)
        register_case_action("histology:slides", "Slides", visible_to=_show_bench)
        register_case_action(
            "histology:staining-case", "Staining and checking", visible_to=_show_bench
        )

        # Gross photographs: on a part's grossing record. A photograph may show a container's
        # label, so downloading one needs the patient-information capability like a requisition.
        owners.register(
            "histology.grossing",
            readable=_readable,
            patient_information=True,
            attachable=lambda user, grossing: can_gross(user),
            changeable=_changeable,
            page_url=_page,
        )


def _show_grossing(user, facts):
    return not facts.gynecology_workflow


def _show_bench(user, facts):
    from cases.status import ACCESSIONED

    return facts.status != ACCESSIONED or facts.cytology_workflow or facts.gynecology_workflow


def _changeable(grossing_id):
    """Under the case's share lock, refuse a gross photograph added to or withdrawn
    from a closed case or a rejected part. add_photographs holds the case already."""
    from django.db import connection

    from cases.models import Case
    from cases.services import refuse_closed
    from jobs.locks import share_lock
    from requisitions.status import require_material

    from .models import Grossing

    owner = Grossing.objects.filter(pk=int(grossing_id)).values_list("part__case_id", "part_id")
    row = owner.first()
    if row is None:
        return
    case_id, part_id = row
    if connection.in_atomic_block:
        share_lock(Case, [case_id])
    refuse_closed(Case.objects.filter(pk=case_id))
    require_material(case_id, [part_id])


def _blocks_with_slides(block_ids):
    from .models import Slide

    return set(
        Slide.objects.filter(block_id__in=list(block_ids)).values_list("block_id", flat=True)
    )


def _readable(user):
    from django.core.exceptions import PermissionDenied

    from cases.selectors import readable_cases

    from .models import Grossing

    try:
        return Grossing.objects.filter(part__case__in=readable_cases(user))
    except PermissionDenied:
        return Grossing.objects.none()


def _page(grossing, user):
    from django.urls import reverse

    return reverse("histology:case", kwargs={"pk": grossing.part.case_id})
