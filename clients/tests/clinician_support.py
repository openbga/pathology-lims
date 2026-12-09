"""Shared builders for the clinician tests: schemes, sites, clinicians and audit reads.

Schemes and sites are created directly (no audit event), so a test counts only the events of the
change it makes. Clinicians are recorded through the service, as a person does.
"""

import json

from clients.clinicians import add_identifier, create_clinician
from clients.models import ClientSite, IdentifierScheme
from core.models import AuditEvent

# Distinctive personal values: a test asserts none of them reaches an audit payload.
PERSONAL = {
    "family_name": "Zzfamily",
    "given_names": "Qqgiven",
    "credentials": "MD",
    "phone": "555-0177",
    "fax": "555-0178",
    "email": "zz.person@example.invalid",
    "urgent_contact": "phone",
    "urgent_contact_note": "Ring the zznote bell",
}
PERSONAL_TEXT = (
    "Zzfamily",
    "Qqgiven",
    "555-0177",
    "555-0178",
    "zz.person@example.invalid",
    "zznote",
)


def make_scheme(code="CLIENT", name="Client's own number", **extra):
    return IdentifierScheme.objects.create(code=code, name=name, **extra)


def make_site(client, code="MAIN", name="Main Office", **extra):
    return ClientSite.objects.create(client=client, code=code, name=name, **extra)


def record_clinician(actor, client, family_name="Example-Hale", identifiers=(), **details):
    """A clinician recorded through the service at `client` (the organization as a whole)."""
    return create_clinician(
        actor=actor,
        client_id=client.pk,
        family_name=family_name,
        identifiers=list(identifiers),
        reason="Recorded for a test",
        **details,
    )


def give(actor, clinician, scheme, value, **confirm):
    return add_identifier(
        actor=actor, clinician_id=clinician.pk, scheme=scheme, value=value, **confirm
    )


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
