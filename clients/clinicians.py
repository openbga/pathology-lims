"""Changes to ordering clinicians, their identifiers and the organizations they work at, and to
the laboratory's identifier schemes. Each change holds the acting account, checks its role on that
reading, locks what it decides from, rechecks the record's revision and records an attributed
audit event in the same transaction.

Lock order. Every change here takes, in this order, those of these locks it needs:

1. the acting account (accounts.acting.hold_actor);
2. the clinician identifier lock (hold_identifiers): every change that can change who holds an
   identifier takes it before it reads anything, so the holders of every identifier it saves are
   read under that one lock, as one consistent state: recording a clinician, adding an identifier,
   deactivating or reactivating an identifier, and editing a clinician (a duplicate notice also
   depends on the revisions of both the recipient and each holder);
3. identifier schemes FOR SHARE (a scheme's own change locks it FOR UPDATE, so retiring a scheme
   waits for an identifier being added under it, and one added later reads it retired);
4. client organizations, then their sites, FOR SHARE (as clients.services takes an organization
   before its sites: deactivating either waits, and one deactivated before is read);
5. the clinician: FOR UPDATE to change it, FOR SHARE to change its identifiers or organizations
   (deactivating it waits for them, and one deactivated before is read);
6. the identifier or the organization link, FOR UPDATE.

A scheme's change holds the acting account and then the scheme FOR UPDATE. clients.services waits
for a clinician in one place, a portal account's access that names who it orders for
(set_portal_access), after the account and its access, which nothing here takes; it never waits
for an identifier or a scheme. So the two orders never cross.

Personal details. A clinician's names and contact details are a person's: the audit records that
they were given or changed, never what they are (_audited), and an identifier's value is not
copied into the audit either: the identifier row, whose value never changes (migration 0004), is
the record of it.
"""

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from accounts.acting import hold_actor
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from jobs.locks import share_lock

from .models import (
    Client,
    ClientSite,
    Clinician,
    ClinicianAffiliation,
    ClinicianIdentifier,
    IdentifierScheme,
    identifier_key,
)
from .permissions import require_clinician_keeper, require_scheme_keeper
from .services import _save_unique as save_unique

SCHEME_FIELDS = ("name", "description", "is_active")
CLINICIAN_FIELDS = (
    "family_name",
    "given_names",
    "credentials",
    "phone",
    "fax",
    "email",
    "urgent_contact",
    "urgent_contact_note",
    "notes",
    "is_active",
)
CLINICIAN_TEXT = (
    "family_name",
    "given_names",
    "credentials",
    "phone",
    "fax",
    "email",
    "urgent_contact_note",
)
# A person's names and contact details: their values never reach the audit.
PERSONAL_FIELDS = (
    "family_name",
    "given_names",
    "phone",
    "fax",
    "email",
    "urgent_contact_note",
)
PERSONAL_VALUE = "(personal detail, not recorded)"

NO_CHANGE = "Change at least one detail before saving."
SCHEME_CHANGED = "This identifier scheme changed. Reload and review the current record."
CLINICIAN_CHANGED = "This clinician changed. Reload and review the current record."
IDENTIFIER_CHANGED = "This identifier changed. Reload and review the current record."
AFFILIATION_CHANGED = "This organization link changed. Reload and review the current record."
CLINICIAN_INACTIVE = (
    "This clinician is inactive. Reactivate the clinician before adding or reactivating their "
    "identifiers or organizations."
)
SCHEME_NOT_OFFERED = "Choose an active identifier scheme."
SCHEME_RETIRED = (
    "This identifier's scheme is retired. A supervisor reactivates the scheme under Identifier "
    "schemes before an identifier under it is reactivated."
)
CLIENT_INACTIVE = "This client organization is inactive. Choose an active organization."
SITE_NOT_OFFERED = "Choose an active site of this organization, or none."
ALREADY_LINKED = "The clinician is already linked to this organization and site."
LINK_ENDED = (
    "The clinician's link to this organization and site was ended. Restore it from the "
    "clinician's page instead."
)
TWICE = "The same identifier is given twice."
NEW_IS_ACTIVE = "A new clinician is recorded active."
NOT_A_FLAG = "Give true or false."
NOT_A_RECORD = "Choose a record from the list."
SCHEME_KIND = "Choose what the scheme is for: clinicians, patients or cases."

# The advisory lock of clinicians' identifiers (PostgreSQL's two-key form; the first key is this
# lock's own, beside clients.services.DIRECTORY_LOCK and the frame's others).
IDENTIFIERS_LOCK = (19563, 0)
# The salt of the duplicate-identifier confirmation tokens, so no other signed value of the
# application can stand for one.
CONFIRMATION_SALT = "clients.clinician-duplicate-identifier-confirmation"


def _reason(reason):
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    return reason


def _flag(name, value):
    """A yes-or-no input as a real bool: anything else is refused, so a truthy value never takes a
    path a checkbox's True would have checked."""
    if not isinstance(value, bool):
        raise ValidationError({name: NOT_A_FLAG})
    return value


def _pk(value, model, name, *, optional=False):
    """The id of a record given as an instance of `model` or as its id (a real integer)."""
    if value is None and optional:
        return None
    if isinstance(value, model):
        value = value.pk
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    raise ValidationError({name: NOT_A_RECORD})


def _require_revision(value):
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValidationError("Give the record's revision as a positive whole number.")


def require_directory_write_isolation():
    if not at_read_committed():
        raise ValidationError(
            "Clinicians and identifier schemes can be saved only at READ COMMITTED."
        )


def normalise_code(value):
    """A code as it is stored: surrounding spaces removed, letters as capitals."""
    return (value or "").strip().upper()


def hold_identifiers():
    """Take the clinician identifier lock until the transaction ends (module docstring, step 2).
    Taking it again in the same transaction does not wait."""
    if not connection.in_atomic_block:
        raise RuntimeError("The identifier lock is held for a transaction; open one first.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", list(IDENTIFIERS_LOCK))


def _held(actor, require):
    """The acting account held until the transaction ends, and its role checked again on that
    reading: a role taken away while the change waited refuses it."""
    require(actor)  # who asks, before anything is locked
    require_directory_write_isolation()
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require(current)
    return current


# --- Identifier schemes ------------------------------------------------------------------------


def new_scheme(*, code, name, description="", kind=IdentifierScheme.Kind.CLINICIAN):
    """Save a new scheme from these values as typed (code in capitals, text stripped), after the
    model's checks. No role check and no audit event: the caller does both."""
    scheme = IdentifierScheme(
        kind=kind,
        code=normalise_code(code),
        name=(name or "").strip(),
        description=(description or "").strip(),
    )
    scheme.full_clean()
    save_unique(scheme)
    return scheme


@transaction.atomic
def create_scheme(
    *, actor, code, name, description="", reason="", kind=IdentifierScheme.Kind.CLINICIAN
):
    """A new scheme of `kind` (IdentifierScheme.Kind), which never changes once saved."""
    if kind not in IdentifierScheme.Kind.values:
        raise ValidationError({"kind": SCHEME_KIND})
    actor = _held(actor, require_scheme_keeper)
    scheme = new_scheme(code=code, name=name, description=description, kind=kind)
    record_event(
        actor=actor,
        action="identifier_scheme.created",
        obj=scheme,
        after=snapshot(scheme),
        reason=(reason or "").strip(),
    )
    return scheme


@transaction.atomic
def update_scheme(*, actor, scheme_id, expected_revision, reason, **data):
    """Rename, describe, retire or reactivate a scheme. Its code and kind never change. A retired
    scheme stays on the identifiers recorded under it and is not offered for new ones."""
    require_scheme_keeper(actor)  # who asks, before the reason and before anything is locked
    reason = _reason(reason)
    if "is_active" in data:
        _flag("is_active", data["is_active"])
    scheme_id = _pk(scheme_id, IdentifierScheme, "scheme")
    _require_revision(expected_revision)
    actor = _held(actor, require_scheme_keeper)
    scheme = IdentifierScheme.objects.select_for_update().get(pk=scheme_id)
    if scheme.revision != expected_revision:
        raise ValidationError(SCHEME_CHANGED)
    before = snapshot(scheme)
    for name in SCHEME_FIELDS:
        if name in data:
            setattr(scheme, name, data[name])
    scheme.name = (scheme.name or "").strip()
    scheme.description = (scheme.description or "").strip()
    scheme.full_clean()
    if snapshot(scheme) == before:
        raise ValidationError(NO_CHANGE)
    scheme.revision += 1
    save_unique(scheme)
    record_event(
        actor=actor,
        action="identifier_scheme.updated",
        obj=scheme,
        before=before,
        after=snapshot(scheme),
        reason=reason,
    )
    return scheme


def _held_scheme(scheme_id, *, refused=SCHEME_NOT_OFFERED):
    """The scheme held FOR SHARE until the transaction ends and read under that lock: an active
    clinician scheme. A retired one takes no new active identifier, whether added or reactivated
    (`refused` says why)."""
    share_lock(IdentifierScheme, [scheme_id])
    scheme = IdentifierScheme.objects.filter(pk=scheme_id).first()
    if scheme is None or scheme.kind != IdentifierScheme.Kind.CLINICIAN or not scheme.is_active:
        raise ValidationError({"scheme": refused})
    return scheme


# --- Duplicate identifiers ---------------------------------------------------------------------


class DuplicateIdentifier(ValidationError):
    """An identifier another active clinician holds under the same scheme: saved only when the
    person confirms what was shown. `holders` maps each such identifier, as (scheme id, value),
    to those clinicians; `confirmation` is the signed token of what the notice shows (_facts),
    which a confirmed save sends back."""

    def __init__(self, holders, confirmation, clinician):
        self.clinician = clinician  # The same reading used to issue the notice.
        self.holders = holders
        self.confirmation = confirmation
        super().__init__(
            "Another active clinician holds this identifier under the same scheme. Check this is "
            "a different clinician, then confirm to save."
        )


def identifier_holders(scheme_id, value, *, exclude=None):
    """Other active clinicians holding an active identifier of scheme `scheme_id` with this value,
    compared by identifier_key (however spaced, punctuated or capitalised), by name."""
    holders = Clinician.objects.filter(
        is_active=True,
        identifiers__is_active=True,
        identifiers__scheme_id=scheme_id,
        identifiers__value_key=identifier_key(value),
    )
    if exclude is not None:
        holders = holders.exclude(pk=getattr(exclude, "pk", exclude))
    return list(holders.distinct().order_by("family_name", "given_names", "pk"))


def _facts(actor, clinician, holders):
    """What a duplicate notice shows, as a confirmation token signs it: who sees it, for which
    clinician, and each identifier's scheme and matching key with the ids and revisions of
    the clinicians shown holding it."""
    return {
        "actor": actor.pk,
        "clinician": [clinician.pk, clinician.revision] if clinician is not None else "new",
        "identifiers": sorted(
            [
                scheme_id,
                identifier_key(value),
                sorted([holder.pk, holder.revision] for holder in found),
            ]
            for (scheme_id, value), found in holders.items()
        ),
    }


def read_confirmation(token):
    """The facts a confirmation token signs, or None when it is not one this application issued
    (forged, altered or empty)."""
    if not isinstance(token, str):
        return None
    try:
        return signing.loads(token, salt=CONFIRMATION_SALT)
    except signing.BadSignature:
        return None


def _check_duplicates(actor, identifiers, *, clinician=None, confirm=False, token=""):
    """The other active clinicians holding each of `identifiers`, by (scheme id, value). When
    there are any, the save goes on only if the person confirmed (`confirm`) the notice `token`
    was issued with, and that notice showed exactly what holds now: the same person, clinician,
    schemes, matching keys and holders. Anything else (another holder, one gone, a changed value,
    another account's or clinician's token, a forged or missing one) raises DuplicateIdentifier
    with a token of what holds now, to be shown again. The caller holds the identifier lock, so
    the holders cannot change before the save."""
    holders = {}
    for identifier in identifiers:
        found = identifier_holders(identifier.scheme_id, identifier.value, exclude=clinician)
        if found:
            holders[identifier.scheme_id, identifier.value] = found
    if not holders:
        return holders
    facts = _facts(actor, clinician, holders)
    if confirm and read_confirmation(token) == facts:
        return holders
    raise DuplicateIdentifier(holders, signing.dumps(facts, salt=CONFIRMATION_SALT), clinician)


# --- Clinicians --------------------------------------------------------------------------------


def _audited(clinician):
    """What the history keeps of a clinician: its fields, with each name and contact detail that is
    given replaced by PERSONAL_VALUE."""
    state = snapshot(clinician)
    for name in PERSONAL_FIELDS:
        if state.get(name):
            state[name] = PERSONAL_VALUE
    return state


def _values(clinician):
    return {name: getattr(clinician, name) for name in CLINICIAN_FIELDS}


def _check_clinician(clinician):
    for name in CLINICIAN_TEXT:
        setattr(clinician, name, (getattr(clinician, name) or "").strip())
    clinician.notes = (clinician.notes or "").strip()
    clinician.full_clean(exclude=["created_by"])


def _identifier(clinician, scheme, value):
    """A new active identifier of `clinician`, checked (its key), not saved."""
    if not isinstance(value, str):
        raise ValidationError({"value": "Give the identifier as text."})
    identifier = ClinicianIdentifier(clinician=clinician, scheme=scheme, value=value.strip())
    identifier.full_clean(exclude=["clinician", "scheme"], validate_constraints=False)
    return identifier


def _held_place(client_id, site_id=None):
    """The organization and site (or None), held FOR SHARE in that order until the transaction
    ends and read under those locks: an active organization and, when given, an active site of
    it."""
    share_lock(Client, [client_id])
    client = Client.objects.filter(pk=client_id).first()
    if client is None or not client.is_active:
        raise ValidationError({"client": CLIENT_INACTIVE})
    site = None
    if site_id is not None:
        share_lock(ClientSite, [site_id])
        site = ClientSite.objects.filter(pk=site_id).first()
        if site is None or site.client_id != client.pk or not site.is_active:
            raise ValidationError({"site": SITE_NOT_OFFERED})
    return client, site


def _held_clinician(clinician_id):
    """The clinician held FOR SHARE until the transaction ends and read under that lock; it must
    be active."""
    share_lock(Clinician, [clinician_id])
    clinician = Clinician.objects.get(pk=clinician_id)
    if not clinician.is_active:
        raise ValidationError(CLINICIAN_INACTIVE)
    return clinician


def _record_identifier(actor, identifier, action, *, before=None, holders=(), reason=""):
    after = _identifier_state(identifier)
    if holders:
        # The person was shown these clinicians holding the same identifier and confirmed.
        after["confirmed_duplicate_of"] = sorted(holder.pk for holder in holders)
    record_event(
        actor=actor, action=action, obj=identifier, before=before, after=after, reason=reason
    )


def _identifier_state(identifier):
    """What the history keeps of an identifier: ids, status and revision; not its value."""
    return {
        "clinician": identifier.clinician_id,
        "scheme": identifier.scheme_id,
        "value": PERSONAL_VALUE,
        "is_active": identifier.is_active,
        "revision": identifier.revision,
    }


def _affiliation_state(affiliation):
    return {
        "clinician": affiliation.clinician_id,
        "client": affiliation.client_id,
        "site": affiliation.site_id,
        "is_active": affiliation.is_active,
        "revision": affiliation.revision,
    }


@transaction.atomic
def create_clinician(
    *,
    actor,
    client_id,
    site_id=None,
    identifiers=(),
    confirm_duplicates=False,
    confirmation="",
    reason="",
    **details,
):
    """Record a new clinician with `details` (CLINICIAN_FIELDS), working at organization
    `client_id` (and its site `site_id`, when given), with `identifiers` ((scheme, value) pairs,
    a scheme as an IdentifierScheme or its id). An identifier another active clinician holds under
    the same scheme raises DuplicateIdentifier unless the person confirmed (`confirm_duplicates`)
    the notice `confirmation` was issued with (_check_duplicates)."""
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    if "is_active" in details and _flag("is_active", details["is_active"]) is not True:
        raise ValidationError({"is_active": NEW_IS_ACTIVE})
    client_id = _pk(client_id, Client, "client")
    site_id = _pk(site_id, ClientSite, "site", optional=True)
    pairs = [
        (_pk(scheme, IdentifierScheme, "scheme"), value) for scheme, value in list(identifiers)
    ]
    actor = _held(actor, require_clinician_keeper)
    hold_identifiers()  # before anything is read (module docstring)
    schemes = {}
    for scheme_id in sorted({scheme_id for scheme_id, _ in pairs}):
        schemes[scheme_id] = _held_scheme(scheme_id)
    client, site = _held_place(client_id, site_id)
    clinician = Clinician(
        created_by=actor,
        **{name: value for name, value in details.items() if name in CLINICIAN_FIELDS},
    )
    clinician.is_active = True
    _check_clinician(clinician)
    new = []
    seen = set()
    for scheme_id, value in pairs:
        identifier = _identifier(clinician, schemes[scheme_id], value)
        key = (scheme_id, identifier_key(identifier.value))
        if key in seen:
            raise ValidationError({"value": TWICE})
        seen.add(key)
        new.append(identifier)
    holders = _check_duplicates(actor, new, confirm=confirm_duplicates, token=confirmation)
    clinician.save()
    record_event(
        actor=actor,
        action="clinician.created",
        obj=clinician,
        after=_audited(clinician),
        reason=(reason or "").strip(),
    )
    affiliation = ClinicianAffiliation(
        clinician=clinician, client=client, site=site, created_by=actor
    )
    save_unique(affiliation)
    record_event(
        actor=actor,
        action="clinician_affiliation.added",
        obj=affiliation,
        after=_affiliation_state(affiliation),
    )
    for identifier in new:
        identifier.clinician = clinician
        identifier.created_by = actor
        save_unique(identifier)
        _record_identifier(
            actor,
            identifier,
            "clinician_identifier.added",
            holders=holders.get((identifier.scheme_id, identifier.value), ()),
        )
    return clinician


@transaction.atomic
def update_clinician(
    *,
    actor,
    clinician_id,
    expected_revision,
    reason,
    confirm_duplicates=False,
    confirmation="",
    **data,
):
    """Change a clinician's details or status (CLINICIAN_FIELDS). A reason is required.
    Reactivating a clinician whose identifiers another active clinician holds raises
    DuplicateIdentifier unless the person confirmed the notice `confirmation` was issued with."""
    require_clinician_keeper(actor)  # who asks, before the reason and before anything is locked
    reason = _reason(reason)
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    if "is_active" in data:
        _flag("is_active", data["is_active"])
    clinician_id = _pk(clinician_id, Clinician, "clinician")
    _require_revision(expected_revision)
    actor = _held(actor, require_clinician_keeper)
    hold_identifiers()  # Each edit advances the revision signed in a duplicate notice.
    clinician = Clinician.objects.select_for_update().get(pk=clinician_id)
    if clinician.revision != expected_revision:
        raise ValidationError(CLINICIAN_CHANGED)
    was_active = clinician.is_active
    unchanged = _values(clinician)
    before = _audited(clinician)
    for name in CLINICIAN_FIELDS:
        if name in data:
            setattr(clinician, name, data[name])
    _check_clinician(clinician)
    if _values(clinician) == unchanged:
        raise ValidationError(NO_CHANGE)
    holders = {}
    if clinician.is_active and not was_active:
        holders = _check_duplicates(
            actor,
            list(clinician.identifiers.filter(is_active=True)),
            clinician=clinician,
            confirm=confirm_duplicates,
            token=confirmation,
        )
    clinician.revision += 1
    clinician.save()
    after = _audited(clinician)
    changed = sorted(
        name for name in PERSONAL_FIELDS if getattr(clinician, name) != unchanged[name]
    )
    if changed:
        after["personal_details_changed"] = changed
    if holders:
        after["confirmed_duplicate_of"] = sorted(
            {holder.pk for found in holders.values() for holder in found}
        )
    record_event(
        actor=actor,
        action="clinician.updated",
        obj=clinician,
        before=before,
        after=after,
        reason=reason,
    )
    return clinician


@transaction.atomic
def add_identifier(
    *, actor, clinician_id, scheme, value, confirm_duplicates=False, confirmation="", reason=""
):
    """Give an active clinician another identifier, its value exactly as written apart from
    surrounding spaces, under an active scheme."""
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    scheme_id = _pk(scheme, IdentifierScheme, "scheme")
    clinician_id = _pk(clinician_id, Clinician, "clinician")
    actor = _held(actor, require_clinician_keeper)
    hold_identifiers()
    scheme = _held_scheme(scheme_id)
    clinician = _held_clinician(clinician_id)
    identifier = _identifier(clinician, scheme, value)
    identifier.created_by = actor
    if clinician.identifiers.filter(
        is_active=True, scheme=scheme, value_key=identifier.value_key
    ).exists():
        raise ValidationError({"value": "This clinician already has this identifier."})
    holders = _check_duplicates(
        actor, [identifier], clinician=clinician, confirm=confirm_duplicates, token=confirmation
    )
    save_unique(identifier)
    _record_identifier(
        actor,
        identifier,
        "clinician_identifier.added",
        holders=holders.get((identifier.scheme_id, identifier.value), ()),
        reason=(reason or "").strip(),
    )
    return identifier


@transaction.atomic
def update_identifier(
    *,
    actor,
    identifier_id,
    expected_revision,
    reason,
    is_active,
    confirm_duplicates=False,
    confirmation="",
):
    """Deactivate an identifier (one written wrongly, or no longer used), or reactivate it. Its
    scheme and value never change. A reason is required."""
    require_clinician_keeper(actor)  # who asks, before the reason and before anything is locked
    reason = _reason(reason)
    is_active = _flag("is_active", is_active)
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    identifier_id = _pk(identifier_id, ClinicianIdentifier, "identifier")
    _require_revision(expected_revision)
    actor = _held(actor, require_clinician_keeper)
    hold_identifiers()
    # Its clinician and scheme never change (migration 0004), so this reading names the locks.
    found = (
        ClinicianIdentifier.objects.filter(pk=identifier_id)
        .values("clinician_id", "scheme_id")
        .get()
    )
    clinician = None
    if is_active:
        _held_scheme(found["scheme_id"], refused=SCHEME_RETIRED)
        clinician = _held_clinician(found["clinician_id"])
    identifier = ClinicianIdentifier.objects.select_for_update().get(pk=identifier_id)
    if identifier.revision != expected_revision:
        raise ValidationError(IDENTIFIER_CHANGED)
    if identifier.is_active == is_active:
        raise ValidationError(NO_CHANGE)
    holders = {}
    if is_active:
        if clinician.identifiers.filter(
            is_active=True, scheme_id=identifier.scheme_id, value_key=identifier.value_key
        ).exists():
            raise ValidationError("The clinician already has this identifier active.")
        holders = _check_duplicates(
            actor, [identifier], clinician=clinician, confirm=confirm_duplicates, token=confirmation
        )
    before = _identifier_state(identifier)
    identifier.is_active = is_active
    identifier.revision += 1
    save_unique(identifier)
    _record_identifier(
        actor,
        identifier,
        "clinician_identifier.updated",
        before=before,
        holders=holders.get((identifier.scheme_id, identifier.value), ()),
        reason=reason,
    )
    return identifier


# --- Organizations a clinician works at --------------------------------------------------------


@transaction.atomic
def add_affiliation(*, actor, clinician_id, client_id, site_id=None, reason=""):
    """Link an active clinician to an active organization, or to one of its active sites."""
    client_id = _pk(client_id, Client, "client")
    site_id = _pk(site_id, ClientSite, "site", optional=True)
    clinician_id = _pk(clinician_id, Clinician, "clinician")
    actor = _held(actor, require_clinician_keeper)
    client, site = _held_place(client_id, site_id)
    clinician = _held_clinician(clinician_id)
    existing = ClinicianAffiliation.objects.filter(
        clinician=clinician, client=client, site=site
    ).first()
    if existing is not None:
        raise ValidationError(ALREADY_LINKED if existing.is_active else LINK_ENDED)
    affiliation = ClinicianAffiliation(
        clinician=clinician, client=client, site=site, created_by=actor
    )
    save_unique(affiliation)
    record_event(
        actor=actor,
        action="clinician_affiliation.added",
        obj=affiliation,
        after=_affiliation_state(affiliation),
        reason=(reason or "").strip(),
    )
    return affiliation


@transaction.atomic
def update_affiliation(*, actor, affiliation_id, expected_revision, reason, is_active):
    """End a clinician's link to an organization or site (the clinician no longer works there),
    or restore it. A reason is required; restoring needs the clinician, the organization and the
    site active."""
    require_clinician_keeper(actor)  # who asks, before the reason and before anything is locked
    reason = _reason(reason)
    is_active = _flag("is_active", is_active)
    affiliation_id = _pk(affiliation_id, ClinicianAffiliation, "affiliation")
    _require_revision(expected_revision)
    actor = _held(actor, require_clinician_keeper)
    # Its clinician, organization and site never change (migration 0004).
    found = (
        ClinicianAffiliation.objects.filter(pk=affiliation_id)
        .values("clinician_id", "client_id", "site_id")
        .get()
    )
    if is_active:
        _held_place(found["client_id"], found["site_id"])
        _held_clinician(found["clinician_id"])
    affiliation = ClinicianAffiliation.objects.select_for_update().get(pk=affiliation_id)
    if affiliation.revision != expected_revision:
        raise ValidationError(AFFILIATION_CHANGED)
    if affiliation.is_active == is_active:
        raise ValidationError(NO_CHANGE)
    before = _affiliation_state(affiliation)
    affiliation.is_active = is_active
    affiliation.revision += 1
    affiliation.save()
    record_event(
        actor=actor,
        action="clinician_affiliation.updated",
        obj=affiliation,
        before=before,
        after=_affiliation_state(affiliation),
        reason=reason,
    )
    return affiliation
