from django.apps import AppConfig


class CatalogConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "catalog"
    verbose_name = "Reference data"

    def ready(self):
        from accounts.setup import register_starter

        from .starter import load_for_setup, missing_starter

        register_starter("reference lists", missing_starter, load_for_setup)
