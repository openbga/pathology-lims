from django.apps import AppConfig


class CasesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "cases"
    verbose_name = "Cases"

    def ready(self):
        from attachments import owners
        from catalog.usage import register_prefix_use
        from core.patient_information import mark

        from . import lookups  # noqa: F401 - register the accession lookups once
        from .models import Part
        from .permissions import can_accession

        mark(Part, "container_label")

        # A case type's prefix is on its case numbers: it never changes once a case uses it.
        register_prefix_use(_prefix_in_use)

        # Scans share the case scope and also require permission to view patient information.
        owners.register(
            "cases.case",
            readable=_readable,
            patient_information=True,
            attachable=lambda user, case: can_accession(user),
            page_url=_page,
        )


def _prefix_in_use(case_type_id):
    from .models import Case

    return Case.objects.filter(case_type_id=case_type_id).exists()


def _readable(user):
    from django.core.exceptions import PermissionDenied

    from .models import Case
    from .selectors import readable_cases

    try:
        return readable_cases(user)
    except PermissionDenied:
        return Case.objects.none()


def _page(case, user):
    from django.urls import reverse

    return reverse("cases:detail", kwargs={"pk": case.pk})
