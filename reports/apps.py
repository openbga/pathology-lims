from django.apps import AppConfig


class ReportsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "reports"
    verbose_name = "Reports"

    def ready(self):
        from cases.actions import register_case_action, register_case_panel
        from cases.corrections import when_case_left
        from cases.permissions import can_accession
        from cases.status import register_stage
        from core.patient_information import mark

        from . import lookups  # noqa: F401 - register the copy recipient lookup once
        from .dashboard import register_figures
        from .delivery import end_for_case
        from .models import AmendmentRevision, ReportFile, ReportVersion
        from .stage import SIGNED_OUT, SIGNED_OUT_LABEL, signed_out

        register_figures()
        when_case_left(end_for_case)

        # A version's content and PDF hold the patient's identity (reports.selectors decides who
        # reads them): kept out of audit details, kept typing and notices by name.
        mark(ReportVersion, "content")
        mark(ReportFile, "pdf")
        mark(AmendmentRevision, "amendment_values")

        # Signed out once the case has its original version: a closed stage, after Ready for
        # review (histology, earlier in INSTALLED_APPS), so the worklist, the unassigned list, the
        # case list's Open choice and the dashboards' work in progress leave the case out.
        register_stage(SIGNED_OUT, SIGNED_OUT_LABEL, signed_out(), closed=True)

        register_case_action(
            "reports:copies",
            "Copy recipients",
            visible_to=lambda user, facts: can_accession(user),
            clinical=True,
        )
        # A clinical case has no Pathologist page, where the others offer Sign out.
        register_case_action("reports:sign", "Sign out", visible_to=_signs_clinical, clinical=True)
        # The case's report versions on its page (number, signer, time: never a checksum or the
        # content), for every staff role that opens the case, once it has one.
        register_case_panel("reports/_case_versions.html", _case_versions)


def _signs_clinical(user, facts):
    """The page says what is still missing, a permission too."""
    from cases.status import is_closed
    from signout.permissions import is_pathologist, own_roles

    return (
        facts.clinical_workflow and not is_closed(facts.status) and is_pathologist(own_roles(user))
    )


def _case_versions(user, facts):
    from .selectors import case_versions

    versions = case_versions(user, facts.pk)
    return {"versions": versions} if versions else None
