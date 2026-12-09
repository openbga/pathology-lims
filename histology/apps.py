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

        # At grossing, then In histology once every part has its grossing record.
        status.register()

        # Gross photographs: on a part's grossing record. A photograph may show a container's
        # label, so downloading one needs the patient-information capability like a requisition.
        owners.register(
            "histology.grossing",
            readable=_readable,
            patient_information=True,
            attachable=lambda user, grossing: can_gross(user),
            page_url=_page,
        )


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
