from django.apps import AppConfig


class ClientsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "clients"
    verbose_name = "Client organizations"

    def ready(self):
        from django.contrib.auth import get_user_model

        from accounts.setup import register_starter

        from . import dashboard, signals
        from .setup import load_for_setup, pending

        signals.connect(get_user_model())
        register_starter("identifier schemes", pending, load_for_setup)
        dashboard.register_figures()
