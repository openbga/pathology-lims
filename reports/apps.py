from django.apps import AppConfig


class ReportsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "reports"
    verbose_name = "Reports"

    def ready(self):
        from cases.status import register_stage
        from core.patient_information import mark

        from .models import ReportFile, ReportVersion
        from .stage import SIGNED_OUT, SIGNED_OUT_LABEL, signed_out

        # A version's content and PDF hold the patient's identity (reports.selectors decides who
        # reads them): kept out of audit details, kept typing and notices by name.
        mark(ReportVersion, "content")
        mark(ReportFile, "pdf")

        # Signed out once the case has its original version: a closed stage, after Ready for
        # review (histology, earlier in INSTALLED_APPS), so the worklist, the unassigned list, the
        # case list's Open choice and the dashboards' work in progress leave the case out.
        register_stage(SIGNED_OUT, SIGNED_OUT_LABEL, signed_out(), closed=True)
