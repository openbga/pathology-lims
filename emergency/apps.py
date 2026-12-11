from django.apps import AppConfig


class EmergencyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "emergency"
    verbose_name = "Emergency access"

    def ready(self):
        # A case moved to another patient or cancelled ends every use in force on it.
        from cases.corrections import when_case_left

        from .services import end_for_case

        when_case_left(end_for_case)
