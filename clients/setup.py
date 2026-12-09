"""Starter identifier schemes registered with setup_lab.

Run by the deployment's operator, who has shell access: nothing here checks a role, and no page
calls it. Every scheme it adds is attributed to the administrator setup names and audited.
"""

from django.core.exceptions import ValidationError

from core.audit import record_event, snapshot

from .clinicians import new_scheme, require_directory_write_isolation
from .models import IdentifierScheme

# The starter: names a laboratory in any country can use, and edit, rename or retire. No national
# format is checked: the laboratory writes what each scheme means in its description.
STARTER_SCHEMES = (
    {
        "code": "NPN",
        "name": "National provider number",
        "description": "The number a national authority gives the clinician as a provider, as "
        "written on the requisition (in the United States, the NPI).",
    },
    {
        "code": "REG",
        "name": "Professional registration number",
        "description": "The clinician's number with the body that licenses or registers them, "
        "with the body's name where it matters.",
    },
    {
        "code": "CLIENT",
        "name": "Client's own number",
        "description": "The number a client organization gives the clinician in its own system. "
        "Two clinicians at different clients may share one.",
    },
)


def _kept(kind=IdentifierScheme.Kind.CLINICIAN):
    """(codes, names in lower case) of the schemes the laboratory keeps, active or retired: a
    starter with one of these is not added, so a scheme the laboratory renamed or retired does
    not come back."""
    rows = IdentifierScheme.objects.filter(kind=kind).values_list("code", "name")
    return {code for code, _ in rows}, {name.lower() for _, name in rows}


def pending():
    """Whether setup has starter schemes to add."""
    codes, names = _kept()
    return any(
        row["code"] not in codes and row["name"].lower() not in names for row in STARTER_SCHEMES
    )


def load_starter_schemes(*, actor, reason, starters=None):
    """Create each scheme in `starters` whose code and name no clinician scheme has yet,
    attributed to `actor` with `reason`, inside the caller's transaction. Returns (created
    schemes, skipped (name, why) pairs). Never changes a scheme that exists."""
    require_directory_write_isolation()
    starters = STARTER_SCHEMES if starters is None else starters
    created, skipped = [], []
    codes, names = _kept()
    for row in starters:
        if row["code"] in codes or row["name"].lower() in names:
            continue
        try:
            scheme = new_scheme(**row)
        except ValidationError as exc:
            skipped.append((row["name"], " ".join(exc.messages)))
            continue
        record_event(
            actor=actor,
            action="identifier_scheme.created",
            obj=scheme,
            after=snapshot(scheme),
            reason=reason,
        )
        created.append(scheme)
    return created, skipped


def load_for_setup(*, actor, reason):
    """Messages and warnings for setup_lab's registered starter."""
    created, skipped = load_starter_schemes(actor=actor, reason=reason)
    messages = []
    if created:
        names = ", ".join(scheme.name for scheme in created)
        messages.append(f"Added {len(created)} starter identifier schemes: {names}.")
    return messages, [
        f"Starter identifier scheme {name} was not added: {why}." for name, why in skipped
    ]
