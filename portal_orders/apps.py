from django.apps import AppConfig


class PortalOrdersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "portal_orders"
    verbose_name = "Portal orders"

    def ready(self):
        from core import patient_information

        from .models import MARKED

        patient_information.mark("portal_orders.portalorder", *MARKED)
