"""What `setup_lab` adds for this app: the starter identifier schemes for patients, registered with
accounts.setup.register_starter in patients.apps (pending, load_for_setup).

Run by the deployment's operator, who has shell access: nothing here checks a role, and no page
calls it. Every scheme it adds is attributed to the administrator setup names and audited. A
scheme the laboratory has, active or retired, under a starter's code or name, is never changed and
the starter is not added.
"""

from django.core.exceptions import ValidationError
from django.db.models import Q, Value
from django.db.models.functions import Lower
from django.views.decorators.debug import sensitive_variables

from clients.clinicians import new_scheme, normalise_code, require_directory_write_isolation
from clients.models import IdentifierScheme
from core.audit import record_event, snapshot

# The starter: names a laboratory in any country can use, and edit, rename or retire. No national
# format is checked: the laboratory writes what each scheme means in its description.
STARTER_SCHEMES = (
    {
        "code": "MRN",
        "name": "Medical record number",
        "description": "The number a hospital, clinic or practice gives the patient in its own "
        "records. Give that organization as the issuer: two issuers can give the same number.",
    },
    {
        "code": "HEALTH",
        "name": "National or regional health number",
        "description": "A number a national or regional health service gives the patient, where "
        "the patient's country or region has one. Give the issuing service as the issuer.",
    },
)
KIND = IdentifierScheme.Kind.PATIENT


@sensitive_variables()
def _missing(starters):
    """The starters no patient scheme stands for yet, active or retired: none under the starter's
    code, and none whose name the database compares as the same (the identifier_scheme_name rule,
    PostgreSQL's lower() under the database's collation: the one comparison, as clients.setup
    makes it for clinicians)."""
    schemes = IdentifierScheme.objects.filter(kind=KIND).alias(name_key=Lower("name"))
    for row in starters:
        code = normalise_code(row["code"])
        name_key = Lower(Value((row["name"] or "").strip()))
        if not schemes.filter(Q(code=code) | Q(name_key=name_key)).exists():
            yield row


@sensitive_variables()
def pending():
    """Whether setup has starter schemes to add."""
    return any(_missing(STARTER_SCHEMES))


@sensitive_variables()
def load_starter_schemes(*, actor, reason, starters=None):
    """Create each scheme in `starters` whose code and name no patient scheme has yet, attributed
    to `actor` with `reason`, inside the caller's transaction. Returns (created schemes, skipped
    (name, why) pairs). Never changes a scheme that exists."""
    require_directory_write_isolation()
    starters = STARTER_SCHEMES if starters is None else starters
    created, skipped = [], []
    for row in list(_missing(starters)):
        try:
            scheme = new_scheme(kind=KIND, **row)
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


@sensitive_variables()
def load_for_setup(*, actor, reason):
    """Add the missing starter schemes, attributed to `actor`, for setup_lab: (messages of what
    was added, warnings of what was left out)."""
    created, skipped = load_starter_schemes(actor=actor, reason=reason)
    added = []
    if created:
        names = ", ".join(scheme.name for scheme in created)
        added.append(f"Added {len(created)} starter patient identifier schemes: {names}.")
    left_out = [
        f"Starter patient identifier scheme {name} was not added: {why}." for name, why in skipped
    ]
    return added, left_out
