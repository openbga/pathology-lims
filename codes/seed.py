"""Demonstration seed for the code systems (core.seeding): one invented code system of site codes,
loaded twice through the audited services as the demonstration's laboratory supervisor, so its
page shows two loads, a changed display text, a retired concept and a history.

The codes and texts are invented for the demonstration; no published code system is loaded. The
seed adds the code system only while its address is free, and loads only into the code system it
added, so a laboratory's own edits stay as they are. It then codes the site of one example case,
through the audited coding service, once.
"""

import hashlib

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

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


# The site of part A of the case demo_pathologist takes (signout.seed), coded by accessioning;
# its diagnosis stays uncoded, so it shows on Uncoded diagnoses.
SITE_CODES = {"DEMO-REQ-003": "DS-002"}
SITE_ACTOR = "demo_client_services"


def seed_records(ctx):
    """Code the site of the demonstration's examples, once: a case with a coded value (from an
    earlier run, or chosen by someone since) is left as it is."""
    from cases.seed import demo_cases

    from .coding import add_site_code
    from .models import CodedValue, Concept

    actor = User.objects.filter(username=SITE_ACTOR, is_active=True).first()
    cases = demo_cases(SITE_CODES)
    if actor is None or not cases:
        return
    for ref, code in SITE_CODES.items():
        case = cases.get(ref)
        concept = Concept.objects.filter(system__address=ADDRESS, code=code).first()
        if case is None or concept is None or CodedValue.objects.filter(case=case).exists():
            continue
        part = case.parts.order_by("sequence").first()
        try:
            with transaction.atomic():
                add_site_code(actor=actor, case_id=case.pk, part_id=part.pk, concept_id=concept.pk)
        except ValidationError, PermissionDenied:
            if ctx.stdout is not None:
                ctx.stdout.write(f"Code systems: left the site of {case} uncoded.")
