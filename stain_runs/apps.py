from django.apps import AppConfig


class StainRunsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "stain_runs"
    verbose_name = "Stain runs"

    def ready(self):
        from . import lookups  # noqa: F401 - register the slide picker
