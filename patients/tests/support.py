"""Shared builders for the patient tests: distinctive patient values and audit reads.

Every value below is invented and unusual, so a test can assert that none of them reaches an audit
payload, a token or an error message. Synthetic data only.
"""

import json
from datetime import date

from core.models import AuditEvent
from patients.services import create_patient

FAMILY = "Zzfamily"
GIVEN = "Qqgiven"
OTHER = "Xxother"
ADDRESS = "1 Zzstreet"
CITY = "Zzcity"
PHONE = "555-0177"
IDENTIFIER = "DEMO-ZZ-778899"
BIRTH_DATE = date(1961, 4, 17)

MARKED = {
    "family_name": FAMILY,
    "given_names": GIVEN,
    "other_names": OTHER,
    "address_line1": ADDRESS,
    "city": CITY,
    "phone": PHONE,
    "birth_date": BIRTH_DATE,
}
# What must never appear in an audit event or a confirmation token, as text.
MARKED_TEXT = (FAMILY, GIVEN, OTHER, ADDRESS, CITY, PHONE, IDENTIFIER, "778899", "1961-04-17")


def record_patient(actor, sex, identifiers=(), **details):
    """A patient recorded through the service with the marked values (override any of them), read
    back as the row: the service returns facts only (patients.services), a test reads the row."""
    from patients.models import Patient

    recorded = create_patient(
        actor=actor,
        sex=sex,
        identifiers=list(identifiers),
        reason="Recorded for a test",
        **{**MARKED, **details},
    )
    return Patient.objects.get(pk=recorded.pk)


def row_of(facts):
    """The row a service's facts stand for (a test reads it; the application never hands it out)."""
    from patients.models import Patient, PatientIdentifier
    from patients.selectors import IdentifierFacts

    model = PatientIdentifier if isinstance(facts, IdentifierFacts) else Patient
    return model.objects.get(pk=facts.pk)


def events(action=None, object_type=None, skip=0):
    """Audit events in the order they were recorded, the first `skip` left out (the history is
    append-only, so a test marks where it stands with len(events()))."""
    found = AuditEvent.objects.order_by("occurred_at", "pk")
    if action:
        found = found.filter(action=action)
    if object_type:
        found = found.filter(object_type=object_type)
    return list(found)[skip:]


def payload_text(*found):
    """The raw JSON text of the before and after of these audit events."""
    return " ".join(json.dumps([event.before, event.after]) for event in found)
