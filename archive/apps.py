from django.apps import AppConfig


class ArchiveConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "archive"
    verbose_name = "Archive"

    def ready(self):
        from cases.actions import register_case_panel

        from . import dashboard
        from .selectors import case_panel

        register_case_panel("archive/_case_panel.html", case_panel)
        dashboard.register_figures()
