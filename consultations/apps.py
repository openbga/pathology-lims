from django.apps import AppConfig


class ConsultationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "consultations"

    def ready(self):
        from core.patient_information import mark

        from .models import PROTECTED_FIELDS, ReceiptRevision

        mark(ReceiptRevision, *PROTECTED_FIELDS)
