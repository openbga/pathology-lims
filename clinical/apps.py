from django.apps import AppConfig


class ClinicalConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "clinical"
    verbose_name = "Clinical test orders"

    def ready(self):
        from cases.actions import register_case_panel

        from .selectors import case_panel

        register_case_panel("clinical/_case_panel.html", case_panel)
