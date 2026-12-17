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
        from .models import Case, CaseCorrection, Part, case_label

        mark(Case, "age_value", "age_unit")
        mark(Part, "container_label")
        # What a correction replaced, where it is patient information (cases.corrections).
        mark(CaseCorrection, "previous_container_label", "previous_age_value", "previous_age_unit")

        # The case figures of the supervisor's and accessioning's dashboards.
        from .dashboard import register_figures

        register_figures()

        # A case type's prefix is on its case numbers: it never changes once a case uses it.
        register_prefix_use(_prefix_in_use)

        # A merge of patient records moves the merged record's cases (patients.merging).
        from patients.merging import when_patients_merged

        from .corrections import cases_of_patient, move_cases_for_merge

        when_patients_merged("cases", listed=cases_of_patient, move=move_cases_for_merge)

        # Scans share the case scope and also require permission to view patient information.
        owners.register(
            "cases.case",
            readable=_readable,
            patient_information=True,
            attachable=_attachable,
            changeable=_changeable,
            page_url=_page,
            display_name=lambda ref: case_label(ref.number, ref.is_demonstration),
            # A use of emergency access in force on the case lets its person download the case's
            # files too, each download marked with the use (emergency.access).
            patient_grant=_emergency_grant,
        )


def _attachable(user, case):
    """Whether `user` may add files to `case`: an accessioner's, to a case that is not closed (the
    attachment policy, attachments.services.attach). The closed case is read under the case's
    share lock (_changeable)."""
    from django.core.exceptions import ValidationError

    from .permissions import can_accession

    if not can_accession(user):
        return False
    try:
        _changeable(case.pk)
    except ValidationError:
        return False
    return True


def _changeable(case_id):
    """Refuse a file added to or withdrawn from a closed case (cases.services.refuse_closed: a
    closed case takes no file and gives none up, the refusal naming its stage), read under the
    case's share lock in the writer's transaction (cases.services.attach_files holds it already; an
    accession has just inserted the case), so a cancellation or a sign-out committed first is seen
    and one asked later waits."""
    from django.db import connection

    from jobs.locks import share_lock

    from .models import Case
    from .services import refuse_closed

    case_id = int(case_id)  # an attachment names its owner by text
    if connection.in_atomic_block:
        share_lock(Case, [case_id])
    refuse_closed(Case.objects.filter(pk=case_id))


def _prefix_in_use(case_type_id):
    from .models import Case

    return Case.objects.filter(case_type_id=case_type_id).exists()


def _readable(user):
    from django.core.exceptions import PermissionDenied

    from .models import Case
    from .selectors import case_references

    try:
        return case_references(user)
    except PermissionDenied:
        return Case.objects.none().values_list("pk", "number", "is_demonstration", named=True)


def _emergency_grant(user, owner_id, locked):
    """The use of emergency access in force on case `owner_id` for `user` (the capability is
    decided by attachments), from the page's reading, or held and read again under its lock. None
    on a cancelled case: a use gives nothing there (readable_cases leaves it out)."""
    from core.ids import whole_number
    from emergency import access

    from .selectors import readable_cases

    case_id = whole_number(str(owner_id))
    if case_id is None:
        return None
    if locked:
        use = access.use_of(access.locked_grant(user, case_id))
    elif not access.is_eligible(user):
        return None
    else:
        use = access.use_in_force(user, case_id)
    if use is not None and not readable_cases(user).filter(pk=case_id).exists():
        return None
    return use


def _page(case, user):
    from django.urls import reverse

    return reverse("cases:detail", kwargs={"pk": case.pk})
