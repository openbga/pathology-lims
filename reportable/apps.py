from django.apps import AppConfig


class ReportableConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "reportable"
    verbose_name = "Reportable tumors"

    def ready(self):
        from .dashboard import register_figures

        register_figures()
