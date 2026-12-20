from django.apps import AppConfig


class RetentionConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "retention"
    verbose_name = "Retention"

    def ready(self):
        from cases.actions import register_case_panel

        from .dates import case_panel

        register_case_panel("retention/_case_panel.html", case_panel)
