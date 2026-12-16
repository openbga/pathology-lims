"""Demonstration seed for the code systems (core.seeding): one invented code system of site codes,
loaded twice through the audited services as the demonstration's laboratory supervisor, so its
page shows two loads, a changed display text, a retired concept and a history.

The codes and texts are invented for the demonstration; no published code system is loaded. The
seed adds the code system only while its address is free, and loads only into the code system it
added, so a laboratory's own edits stay as they are.
"""

import hashlib

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User

from .loading import ReadFile
from .models import CodeSystem
from .services import create_code_system, load_concepts

SEED_ACTOR = "demo_supervisor"
REASON = "Demonstration seed"
ADDRESS = "https://pathlab.example.invalid/codes/demo-sites"
SYSTEM = {
    "name": "Demonstration site codes",
    "address": ADDRESS,
    "licence_note": "Invented codes of the demonstration laboratory, marked as demonstration "
    "values. No licence is needed.",
}
FIRST = {
    "DS-001": "Skin, head and neck (demonstration)",
    "DS-002": "Skin, trunk (demonstration)",
    "DS-003": "Skin, upper limb (demonstration)",
    "DS-004": "Skin, lower limb (demonstration)",
    "DS-010": "Colon (demonstration)",
    "DS-011": "Rectum (demonstration)",
    "DS-020": "Stomach (demonstration)",
    "DS-030": "Breast (demonstration)",
    "DS-099": "Site not stated (demonstration)",
}
# The second version: a clearer display text, a retired code and a new one.
SECOND = {
    **{code: display for code, display in FIRST.items() if code != "DS-099"},
    "DS-010": "Colon, any segment (demonstration)",
    "DS-040": "Lymph node (demonstration)",
}
LOADS = (
    ("demo-1", FIRST, "First demonstration version"),
    ("demo-2", SECOND, "Second demonstration version: one text clarified, one code retired"),
)


def _read(name, concepts):
    text = "code,display\n" + "".join(f'{code},"{display}"\n' for code, display in concepts.items())
    return ReadFile(
        name=name, sha256=hashlib.sha256(text.encode()).hexdigest(), concepts=dict(concepts)
    )


def seed_setup(ctx):
    actor = User.objects.filter(username=SEED_ACTOR).first()
    if actor is None or CodeSystem.objects.filter(address=ADDRESS).exists():
        return
    try:
        system = create_code_system(actor=actor, reason=REASON, **SYSTEM)
        for version, concepts, reason in LOADS:
            load_concepts(
                actor=actor,
                system_id=system.pk,
                expected_revision=system.revision,
                version=version,
                read=_read(f"demo-site-codes-{version}.csv", concepts),
                reason=reason,
            )
            system.refresh_from_db()
    except ValidationError, PermissionDenied:
        if ctx.stdout is not None:
            ctx.stdout.write("Code systems: left out the demonstration site codes.")


def seed_records(ctx):
    """Code systems are configuration; nothing to add here."""
