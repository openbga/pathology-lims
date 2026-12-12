from django.apps import AppConfig


class RequisitionsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "requisitions"

    def ready(self):
        from accounts.setup import register_starter
        from attachments import owners
        from cases.models import case_label
        from cases.permissions import can_accession

        from . import starter
        from .dashboard import register_figures
        from .models import OralRequest

        register_figures()
        register_starter("deficiency reasons", starter.pending, starter.load_for_setup)
        owners.register(
            OralRequest._meta.label_lower,
            readable=_readable,
            patient_information=True,
            attachable=lambda user, request: can_accession(user),
            changeable=_changeable,
            check_withdrawal=_check_withdrawal,
            page_url=_page,
            display_name=lambda ref: case_label(ref.number, ref.is_demonstration),
        )


def _readable(user):
    """Authorized staff may still read the authorization in a cancelled case's history."""
    from django.core.exceptions import PermissionDenied
    from django.db.models import F

    from cases.selectors import case_records

    from .models import OralRequest

    try:
        scope = case_records(user)
    except PermissionDenied:
        return OralRequest.objects.none()
    return (
        OralRequest.objects.filter(case__in=scope)
        .annotate(number=F("case__number"), is_demonstration=F("case__is_demonstration"))
        .values_list("pk", "case_id", "number", "is_demonstration", named=True)
    )


def _page(ref, user):
    from django.urls import reverse

    return reverse("cases:detail", kwargs={"pk": ref.case_id})


def _changeable(owner_id):
    """Authorization files remain open after signing. Lock case, request, then file.

    Both upload and withdrawal go through this callback. An oral request never changes
    cases, so the case id found before the lock still identifies its case afterwards.
    """
    from django.core.exceptions import ValidationError

    from cases.models import Case
    from core.concurrency import at_read_committed

    from .models import OralRequest

    if not at_read_committed():
        raise ValidationError("Authorization files require READ COMMITTED isolation.")
    request = OralRequest.objects.filter(pk=int(owner_id))
    case_id = request.values_list("case_id", flat=True).first()
    if (
        case_id is None
        or not Case.objects.select_for_update()
        .filter(pk=case_id, cancelled_at__isnull=True)
        .exists()
    ):
        raise ValidationError("A cancelled or missing request cannot change its files.")
    request.select_for_update().values_list("pk", flat=True).get()


def _check_withdrawal(actor, attachment, shown):
    """The case and request serialize changes to the patient and the set of files."""
    from .models import OralRequest
    from .selectors import check_evidence

    request_id = int(attachment.owner_id)
    case_id = OralRequest.objects.values_list("case_id", flat=True).get(pk=request_id)
    check_evidence(actor, shown, case_id, "withdraw", request_id, file_pk=attachment.pk)
