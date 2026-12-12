from django.apps import AppConfig


class ProcessingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "processing"
    verbose_name = "Processing"

    def ready(self):
        from cases.actions import register_case_panel

        from . import lookups  # noqa: F401 - register the cassette lookup once
        from .pages import case_panel

        register_case_panel("processing/_case_panel.html", case_panel)
