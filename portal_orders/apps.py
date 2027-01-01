from django.apps import AppConfig


class PortalOrdersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "portal_orders"
    verbose_name = "Portal orders"

    def ready(self):
        from core import patient_information

        from .dashboard import register_figures
        from .models import MARKED

        register_figures()
        patient_information.mark("portal_orders.portalorder", *MARKED)
