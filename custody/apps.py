from django.apps import AppConfig


class CustodyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "custody"
    verbose_name = "Custody"

    def ready(self):
        from cases.actions import register_case_panel

        from .selectors import case_panel

        register_case_panel("custody/_case_panel.html", case_panel)
