from django.apps import AppConfig


class BillingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "billing"
    verbose_name = "Billing"

    def ready(self):
        from cases.actions import register_case_panel
        from core import patient_information

        from .dashboard import register_figures
        from .models import MARKED
        from .selectors import case_panel

        patient_information.mark("billing.billingdetails", *MARKED)
        register_case_panel("billing/_case_panel.html", case_panel)
        register_figures()
