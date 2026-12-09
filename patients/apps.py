from django.apps import AppConfig


class PatientsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "patients"
    verbose_name = "Patients"

    def ready(self):
        from accounts.setup import register_starter
        from core import patient_information

        from .setup import load_for_setup, pending

        register_starter("patient identifier schemes", pending, load_for_setup)

        from .models import PATIENT_FIELDS

        # The patient's identifying details (docs/safeguards.md): kept out of audit details, kept
        # typing and notices, and shown to staff only with the permission, one reveal at a time.
        patient_information.mark("patients.patient", *PATIENT_FIELDS)
        patient_information.mark("patients.patientidentifier", "value", "value_key")
        # The details a correction replaced, kept as the patient's own are.
        patient_information.mark("patients.patientcorrection", *PATIENT_FIELDS)
