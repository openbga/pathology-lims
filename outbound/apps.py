from django.apps import AppConfig


class OutboundConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "outbound"
    verbose_name = "Outbound messages"

    def ready(self):
        from .dashboard import register_figures

        register_figures()
