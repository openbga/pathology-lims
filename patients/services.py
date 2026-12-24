"""Changes to patients and their identifiers. Each change holds the acting account, checks its role
(and, where the change shows patient information, the permission) on that reading, locks what it
decides from, rechecks the record's revision and records an attributed audit event in the same
transaction. Every one refuses to run at an isolation stricter than READ COMMITTED, where a locked
read would come from a snapshot older than the lock.

Lock order. Every change here takes, in this order, those of these locks it needs:

1. the acting account (accounts.acting.hold_actor);
2. the patient identifier lock (hold_identifiers): every change that can change who holds an
   identifier takes it before it reads anything, so the holders of every identifier it saves are
   read under that one lock, as one consistent state: recording a patient, adding an identifier,
   and deactivating or reactivating a patient or an identifier. A sign-out takes it in shared mode
   to read the patient's identifiers for its report, so such a change waits for a sign-out under
   way and a sign-out for it;
3. the external systems identifiers come from, then identifier schemes, each FOR SHARE by ascending
   id, in the order external_systems.services takes them (a change of a system there, or of a
   scheme in clients.clinicians, locks it FOR UPDATE: retiring one waits for an identifier being
   added with it, and one added later reads it retired);
4. the sex value FOR SHARE (catalog: retiring it waits, and one retired before is read);
5. the patient: FOR UPDATE to change it, FOR SHARE to change its identifiers (deactivating it
   waits for them, and one deactivated before is read);
6. the identifier, FOR UPDATE;
7. the patient number counter (core.numbering), last, only when a patient is recorded.

An external system's, a scheme's or a sex value's own change holds the acting account and then that
row FOR UPDATE, and nothing there waits for a patient, so the orders never cross.

Patient information. The patient's names, date of birth, address and phone and an identifier's
value are marked (patients.apps): core.audit writes PATIENT_VALUE in their place, so a change
history says that they were given or changed (a correction lists the changed fields by name), never
what they hold. No event here copies a value into a field of its own, and no error message quotes
one. Searches (patients.selectors) and reveals (patients.views) read; they change nothing here.

What leaves this module. A change returns the facts of what it changed (patients.selectors
PatientFacts, IdentifierFacts; the age as the range, patients.ages: a change's result is no
reveal), and a DuplicateIdentifier carries the facts of the patients it names: never a patient, an
identifier, a queryset of either or a marked value (patients/tests: test_patients_surface walks
every public function, and the boundary gate test_patient_interfaces_give_only_authorized_facts
classifies each new one). For the accession of a case, which records or names a patient inside
its own change: hold_identifier_holders holds the patients a new patient's identifiers would
duplicate and returns nothing; hold_case_patient holds the case's patient and returns what the case
needs to validate the receipt (patients.selectors.CasePatient, with the sex and collection-year
age range). Every function here that holds a patient's details
is wrapped in django.views.decorators.debug.sensitive_variables, innermost, so an error report shows
none of its variables; each public change also outermost, above its transaction, whose own frame
holds the arguments it was called with.
"""

from datetime import date, datetime

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models.functions import TruncYear
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from catalog.models import SexValue
from clients.models import KEY_MAX, IdentifierScheme, identifier_key
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from core.numbering import next_number
from external_systems.models import ExternalSystem
from jobs.locks import share_lock

from .ages import OLDEST_YEARS, lab_today, range_upper_years, years_before
from .masking import key_digest
from .models import (
    ADDRESS_FIELDS,
    IDENTIFIER_MAX,
    NAME_FIELDS,
    Patient,
    PatientCorrection,
    PatientIdentifier,
    PatientNumberCounter,
    format_number,
)
from .permissions import require_patient_corrector, require_patient_keeper
from .selectors import CasePatient, IdentifierFacts, facts_rows

# What a person records or corrects of a patient (the sex as an id or a SexValue).
TEXT_FIELDS = (*NAME_FIELDS, *ADDRESS_FIELDS, "phone")
DETAIL_FIELDS = (*TEXT_FIELDS, "birth_date", "birth_date_estimated", "sex")

NO_CHANGE = "Change at least one detail before saving."
PATIENT_CHANGED = "This patient changed. Reload and review the current record."
IDENTIFIER_CHANGED = "This identifier changed. Reload and review the current record."
PATIENT_INACTIVE = (
    "This patient is inactive. Reactivate the patient before adding, correcting or reactivating "
    "identifiers."
)
SCHEME_NOT_OFFERED = "Choose an active patient identifier scheme."
SCHEME_RETIRED = (
    "This identifier's scheme is retired. A supervisor reactivates the scheme under Identifier "
    "schemes before an identifier under it is corrected or reactivated."
)
SYSTEM_NOT_OFFERED = "Choose an active external system."
SEX_NOT_OFFERED = "Choose a sex from the laboratory's list."
NAME_OR_IDENTIFIER = (
    "Give the patient's family name, or an identifier for a patient recorded without a name."
)
LAST_IDENTIFIER = (
    "This patient is recorded without a name, so this identifier is the one that names them. Add "
    "another identifier or the family name before deactivating it."
)
BIRTH_DATE_FUTURE = "The date of birth cannot be after today."
BIRTH_DATE_TOO_OLD = f"The date of birth is more than {OLDEST_YEARS} years ago. Check it."
ESTIMATE_NEEDS_DATE = "Give the estimated date of birth, or clear Estimated."
TWICE = "The same identifier is given twice."
ALREADY_HELD = "This patient already has this identifier from this issuer."
HELD_WITHOUT_SYSTEM = (
    "This patient already has this identifier from this issuer, and one of the two names no "
    "external system. Keep one: correct it to name the system, and deactivate the other."
)
NOT_A_FLAG = "Give true or false."
NOT_A_RECORD = "Choose a record from the list."
NOT_TEXT = "Give this as text."
NOT_A_DATE = "Give a date."
NOT_A_NUMBER = "Give a whole number."
ISOLATION = "Patients can be changed only at READ COMMITTED isolation."
CORRECT_ACTIVE = (
    "Only an active identifier is corrected. Reactivate it first, or add the right one."
)
# correct_identifier's `system` left out: the replacement keeps the system the identifier has.
KEEP = object()
# A case's patient (hold_case_patient).
PATIENT_NOT_OFFERED = "This patient is inactive or no longer recorded. Choose another patient."
MERGED_STAYS_INACTIVE = (
    "This record was merged into another patient record and stays inactive. Use the record kept."
)

# The advisory lock of patients' identifiers (PostgreSQL's two-key form; the first key is this
# lock's own, beside clients.clinicians.IDENTIFIERS_LOCK and the frame's others).
IDENTIFIERS_LOCK = (19570, 0)
# The salt of the duplicate-identifier confirmation tokens, so no other signed value of the
# application can stand for one.
CONFIRMATION_SALT = "patients.duplicate-identifier-confirmation"
# How long a duplicate notice can be confirmed (seconds): a page left open longer shows the notice
# again, with what holds then, before anything is saved.
CONFIRMATION_MAX_AGE = 60 * 60


# --- Boundaries ---------------------------------------------------------------------------------


@sensitive_variables()
def _read_committed():
    """Refuse a change at an isolation stricter than READ COMMITTED: there a read under a lock
    comes from the snapshot taken before the lock wait, and a decision from it (who holds an
    identifier, whether a scheme is active) can be stale."""
    if not at_read_committed():
        raise ValidationError(ISOLATION)


@sensitive_variables()
def _reason(reason):
    if reason is not None and not isinstance(reason, str):
        raise ValidationError({"reason": NOT_TEXT})
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    return reason


@sensitive_variables()
def _optional_reason(reason):
    if reason is not None and not isinstance(reason, str):
        raise ValidationError({"reason": NOT_TEXT})
    return (reason or "").strip()


@sensitive_variables()
def _flag(name, value):
    """A yes-or-no input as a real bool: anything else is refused."""
    if not isinstance(value, bool):
        raise ValidationError({name: NOT_A_FLAG})
    return value


@sensitive_variables()
def _pk(value, model, name, *, optional=False):
    """The id of a record given as a saved instance of `model` or as its id (a real integer)."""
    if value is None and optional:
        return None
    if isinstance(value, model):
        if value.pk is None:
            raise ValidationError({name: NOT_A_RECORD})
        return value.pk
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    raise ValidationError({name: NOT_A_RECORD})


@sensitive_variables()
def _revision(value):
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    raise ValidationError({"expected_revision": NOT_A_NUMBER})


@sensitive_variables()
def _text(name, value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError({name: NOT_TEXT})
    return value.strip()


@sensitive_variables()
def _birth_date(value):
    if value is None:
        return None
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValidationError({"birth_date": NOT_A_DATE})
    return value


@sensitive_variables()
def _details(details, *, partial):
    """`details` checked at the boundary: only DETAIL_FIELDS, each of its type. Every field when
    recording (missing text is blank), only those given when correcting (`partial`)."""
    unknown = set(details) - set(DETAIL_FIELDS)
    if unknown:
        raise TypeError(f"Not a patient detail: {', '.join(sorted(unknown))}.")
    typed = {}
    for name in TEXT_FIELDS:
        if name in details or not partial:
            typed[name] = _text(name, details.get(name))
    if "birth_date" in details or not partial:
        typed["birth_date"] = _birth_date(details.get("birth_date"))
    if "birth_date_estimated" in details or not partial:
        typed["birth_date_estimated"] = _flag(
            "birth_date_estimated", details.get("birth_date_estimated", False)
        )
    if "sex" in details:
        typed["sex"] = _pk(details["sex"], SexValue, "sex")
    elif not partial:
        raise ValidationError({"sex": SEX_NOT_OFFERED})
    return typed


@sensitive_variables()
def _held(actor, require):
    """The acting account held until the transaction ends, and its role (and permission) checked
    again on that reading: one taken away while the change waited refuses it."""
    require(actor)  # who asks, before anything is locked
    current = hold_actor(actor)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require(current)
    return current


@sensitive_variables()
def hold_identifiers():
    """Take the patient identifier lock until the transaction ends (module docstring, step 2).
    Taking it again in the same transaction does not wait."""
    if not connection.in_atomic_block:
        raise RuntimeError("The identifier lock is held for a transaction; open one first.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", list(IDENTIFIERS_LOCK))


@sensitive_variables()
def _held_scheme(scheme_id, *, refused=SCHEME_NOT_OFFERED):
    """The scheme held FOR SHARE until the transaction ends and read under that lock: an active
    patient scheme. A retired one takes no new active identifier (`refused` says why)."""
    share_lock(IdentifierScheme, [scheme_id])
    scheme = IdentifierScheme.objects.filter(pk=scheme_id).first()
    if scheme is None or scheme.kind != IdentifierScheme.Kind.PATIENT or not scheme.is_active:
        raise ValidationError({"scheme": refused})
    return scheme


@sensitive_variables()
def _held_system(system_id, *, current=None):
    """The external system held FOR SHARE until the transaction ends and read under that lock: an
    active one, or the identifier's `current` one however it stands now (a retired system stays on
    the identifiers recorded with it). None for an identifier that names none."""
    if system_id is None:
        return None
    share_lock(ExternalSystem, [system_id])
    system = ExternalSystem.objects.filter(pk=system_id).first()
    if system is None or (not system.is_active and system.pk != current):
        raise ValidationError({"system": SYSTEM_NOT_OFFERED})
    return system


@sensitive_variables()
def _held_sex(sex_id, *, current=None):
    """The sex value held FOR SHARE until the transaction ends and read under that lock: an active
    one, or the patient's `current` value however it stands now (a retired value stays on the
    patients recorded with it)."""
    share_lock(SexValue, [sex_id])
    sex = SexValue.objects.filter(pk=sex_id).first()
    if sex is None or (not sex.is_active and sex.pk != current):
        raise ValidationError({"sex": SEX_NOT_OFFERED})
    return sex


@sensitive_variables()
def _given(identifiers):
    """`identifiers` checked at the boundary: (scheme, issuer, value) or (scheme, issuer, value,
    external system), a scheme and a system as a record or its id, as (scheme id, issuer, value,
    system id or None)."""
    given = []
    for row in list(identifiers):
        if not isinstance(row, (tuple, list)) or len(row) not in (3, 4):
            raise ValidationError({"value": NOT_A_RECORD})
        scheme, issuer, value, *system = row
        given.append(
            (
                _pk(scheme, IdentifierScheme, "scheme"),
                issuer,
                value,
                _pk(system[0] if system else None, ExternalSystem, "system", optional=True),
            )
        )
    return given


@sensitive_variables()
def _in_write():
    """Refuse a hold outside a transaction (its locks would end with the statement) or at an
    isolation stricter than READ COMMITTED (_read_committed)."""
    if not connection.in_atomic_block:
        raise RuntimeError("These locks are held for a transaction; open one first.")
    _read_committed()


# --- Duplicate identifiers ----------------------------------------------------------------------


class DuplicateIdentifier(ValidationError):
    """An identifier another active patient holds under the same scheme: saved only when the person
    confirms what was shown. `holders` maps each such identifier, as (scheme id, key digest), to
    the facts of those patients (PatientFacts, never a patient); `confirmation` is the signed token
    of what the notice shows (_facts), which a confirmed save sends back. The message names no
    value and no patient."""

    @sensitive_variables()
    def __init__(self, holders, confirmation=""):
        self.holders = holders
        self.confirmation = confirmation
        super().__init__(
            "Another active patient holds this identifier under the same scheme. Check that this "
            "is a different patient, then confirm to save."
        )


@sensitive_variables()
def _holder_ids(scheme_id, key, *, exclude=None):
    """Ids of the other active patients holding an active identifier of scheme `scheme_id` whose
    matching key is `key`. Read without a lock: the caller locks them and reads them again."""
    holders = PatientIdentifier.objects.filter(
        scheme_id=scheme_id, value_key=key, is_active=True, patient__is_active=True
    )
    if exclude is not None:
        holders = holders.exclude(patient_id=exclude)
    return sorted(set(holders.values_list("patient_id", flat=True)))


@sensitive_variables()
def _facts(actor, patient, holders, subject=None):
    """What a duplicate notice shows, as a confirmation token signs it: who sees it, for which
    patient (its id and revision, as read under its lock), which existing identifier the save
    changes (`subject`: its id and revision, as read under its lock, for a correction or a
    reactivation; None for one added), and each identifier's scheme and keyed digest (never the
    value) with the ids and revisions of the patients shown holding it, as read under their
    locks."""
    return {
        "actor": actor.pk,
        "patient": [patient.pk, patient.revision] if patient is not None else "new",
        "subject": [subject.pk, subject.revision] if subject is not None else None,
        "identifiers": sorted(
            [scheme_id, digest, sorted([holder.pk, holder.revision] for holder in found)]
            for (scheme_id, digest), found in holders.items()
        ),
    }


@sensitive_variables()
def read_confirmation(token):
    """The facts a confirmation token signs, or None when it is not one this application issued
    (forged, altered, empty or older than CONFIRMATION_MAX_AGE)."""
    if not isinstance(token, str) or not token:
        return None
    try:
        return signing.loads(token, salt=CONFIRMATION_SALT, max_age=CONFIRMATION_MAX_AGE)
    except signing.BadSignature:
        return None


@sensitive_variables()
def _check_duplicates(actor, identifiers, *, patient=None, subject=None, confirm=False, token=""):
    """The other active patients holding each of `identifiers`, by (scheme id, key digest), as
    PatientFacts. When there are any, the save goes on only if the person confirmed (`confirm`)
    the notice `token` was issued with, within CONFIRMATION_MAX_AGE, and that notice showed exactly
    what holds now: the same person, patient (and its revision), identifier corrected or
    reactivated (`subject`, and its revision), schemes, identifiers, holders and their revisions.
    Anything else raises DuplicateIdentifier with a token of what holds now.

    Who holds an identifier cannot change meanwhile: the caller holds the identifier lock. What a
    holder's revision says can (a correction of its details takes no identifier lock), so every
    holder is held FOR SHARE, by ascending id, from before its revision is read until the caller's
    transaction ends: the confirmed save is made against the revisions it signs (step 5 of the lock
    order; a correction takes only its own patient, so the order never crosses)."""
    exclude = patient.pk if patient is not None else None
    found_ids = {}
    for identifier in identifiers:
        ids = _holder_ids(identifier.scheme_id, identifier.value_key, exclude=exclude)
        if ids:
            found_ids[identifier.scheme_id, key_digest(identifier.value_key)] = ids
    if not found_ids:
        return {}
    share_lock(Patient, sorted({pk for ids in found_ids.values() for pk in ids}))
    rows = {
        row.pk: row
        for row in facts_rows(
            Patient.objects.filter(pk__in=[pk for ids in found_ids.values() for pk in ids])
        )
    }
    holders = {key: tuple(rows[pk] for pk in ids if pk in rows) for key, ids in found_ids.items()}
    facts = _facts(actor, patient, holders, subject)
    if confirm and read_confirmation(token) == facts:
        return holders
    raise DuplicateIdentifier(holders, signing.dumps(facts, salt=CONFIRMATION_SALT))


@sensitive_variables()
def _confirmed_of(holders, identifier):
    """The ids of the patients the person confirmed this identifier differs from."""
    found = holders.get((identifier.scheme_id, key_digest(identifier.value_key)), ())
    return sorted(holder.pk for holder in found)


# --- Checks -------------------------------------------------------------------------------------


@sensitive_variables()
def _check_patient(patient, *, stored_birth_date=None, recording=True):
    """The model's checks and the date of birth rules (today in the laboratory's zone). The limits
    on the date (not after today, not more than OLDEST_YEARS ago) apply to a date being recorded or
    changed: a date accepted earlier does not block a correction of something else when the
    oldest accepted day has since passed."""
    errors = {}
    try:
        patient.full_clean(
            exclude=["number", "sex", "created_by", "is_demonstration"],
            validate_constraints=False,
        )
    except ValidationError as exc:
        errors.update(exc.message_dict)
    born = patient.birth_date
    if born is not None and (recording or born != stored_birth_date):
        today = lab_today()
        if born > today:
            errors.setdefault("birth_date", []).append(BIRTH_DATE_FUTURE)
        elif born < years_before(today, OLDEST_YEARS):
            errors.setdefault("birth_date", []).append(BIRTH_DATE_TOO_OLD)
    elif born is None and patient.birth_date_estimated:
        errors.setdefault("birth_date", []).append(ESTIMATE_NEEDS_DATE)
    if errors:
        raise ValidationError(errors)


@sensitive_variables()
def _identifier(patient, scheme, issuer, value, system):
    """A new active identifier of `patient`, checked, with its matching keys written by the one
    rule every path compares by (clients.models.identifier_key), not saved."""
    if not isinstance(value, str):
        raise ValidationError({"value": NOT_TEXT})
    identifier = PatientIdentifier(
        patient=patient,
        scheme=scheme,
        issuer=_text("issuer", issuer),
        value=value.strip(),
        system=system,
    )
    errors = None
    try:
        identifier.full_clean(exclude=["patient", "scheme", "system"], validate_constraints=False)
    except ValidationError as exc:
        errors = exc.message_dict  # the messages alone: Django's parameters hold the value
    if errors:
        raise ValidationError(errors)  # outside the except: no chained original either
    key = identifier_key(identifier.value)
    if not key:
        raise ValidationError({"value": "An identifier needs at least one letter or digit."})
    if len(key) > KEY_MAX or len(identifier.value) > IDENTIFIER_MAX:
        raise ValidationError({"value": "This identifier is too long. Shorten it."})
    issuer_key = identifier_key(identifier.issuer)
    if len(issuer_key) > KEY_MAX:
        raise ValidationError({"issuer": "This issuer is too long. Shorten it."})
    identifier.value_key = key
    identifier.issuer_key = issuer_key
    return identifier


@sensitive_variables()
def _identity(identifier):
    """What an identifier is on its patient: its scheme, its external system or that it names none,
    and its issuer and value as compared (the database's patient_identifier_active rule). A
    correction that leaves it the same identifier only writes it better."""
    return (
        identifier.scheme_id,
        identifier.system_id,
        identifier.issuer_key,
        identifier.value_key,
    )


@sensitive_variables()
def _audited(patient):
    """What the history keeps of a patient: its fields and number, each marked field withheld,
    and the sex value's name as it reads now (the history keeps it as it was)."""
    state = snapshot(patient)
    state["number"] = patient.number
    state["sex_name"] = patient.sex.name if patient.sex_id else ""
    return state


@sensitive_variables()
def _identifier_state(identifier):
    """What the history keeps of an identifier: ids, issuer, status and revision, and the scheme's
    and external system's names as they read now. Its value is withheld (marked), and is the
    identifier row's own, which never changes."""
    state = snapshot(identifier)
    state.pop("value_key", None)
    state["scheme_name"] = identifier.scheme.name
    if identifier.system_id is not None:
        state["system_name"] = identifier.system.name
    return state


@sensitive_variables()
def _record_identifier(actor, identifier, action, *, before=None, confirmed=(), reason="", **extra):
    after = _identifier_state(identifier)
    if confirmed:
        # The person was shown these patients holding the same identifier and confirmed.
        after["confirmed_duplicate_of"] = list(confirmed)
    after.update(extra)
    record_event(
        actor=actor, action=action, obj=identifier, before=before, after=after, reason=reason
    )


@sensitive_variables()
def held_already(identifier, *, replacing=None):
    """Why the patient cannot also hold `identifier` active, or "": it repeats one they hold
    (PatientIdentifierQuerySet.same_number), other than the one it is `replacing`. Adding,
    reactivating and correcting all ask here, and so does the page offering to reactivate."""
    held = PatientIdentifier.objects.same_number(identifier)
    if replacing is not None:
        held = held.exclude(pk=replacing.pk)
    systems = set(held.values_list("system_id", flat=True))
    if identifier.system_id in systems:
        return ALREADY_HELD
    return HELD_WITHOUT_SYSTEM if systems else ""


@sensitive_variables()
def _refuse_held(identifier, *, replacing=None):
    refusal = held_already(identifier, replacing=replacing)
    if refusal:
        raise ValidationError({"value": refusal})


@sensitive_variables()
def _active_identifiers(patient_id, *, exclude=None):
    found = PatientIdentifier.objects.filter(patient_id=patient_id, is_active=True)
    if exclude is not None:
        found = found.exclude(pk=exclude)
    return found.exists()


@sensitive_variables()
def _patient_facts(pk):
    """The facts of a patient this module has just changed, as the transaction reads it, inside
    the change's transaction. Its age is the age range whoever acts (patients.ages): a change's
    result is no reveal."""
    return facts_rows(Patient.objects.filter(pk=pk))[0]


@sensitive_variables()
def _identifier_facts(identifier):
    return IdentifierFacts(
        pk=identifier.pk,
        patient=identifier.patient_id,
        scheme=identifier.scheme.name,
        scheme_id=identifier.scheme_id,
        is_active=identifier.is_active,
        revision=identifier.revision,
    )


# --- Patients -----------------------------------------------------------------------------------


@sensitive_variables()  # outermost too: the transaction's own frame holds the arguments
@transaction.atomic
@sensitive_variables()
def create_patient(
    *, actor, identifiers=(), confirm_duplicates=False, confirmation="", reason="", **details
):
    """Record a new patient with `details` (DETAIL_FIELDS: the sex required, as a SexValue or its
    id) and `identifiers` ((scheme, issuer, value), with the external system it comes from as a
    fourth when it has one, each a record or its id: _given), and return its facts (PatientFacts).
    The patient needs a family name or at least one identifier. An identifier another active patient
    holds under the same scheme raises DuplicateIdentifier unless the person confirmed
    (`confirm_duplicates`) the notice `confirmation` was issued with. The number is taken last, so
    it is issued only when the patient commits. The facts are read in the same transaction: a
    failure to read them undoes the patient, its number and its history, so a caller that sees an
    error has recorded nothing."""
    return _patient_facts(
        _record_patient(
            actor=actor,
            identifiers=identifiers,
            confirm_duplicates=confirm_duplicates,
            confirmation=confirmation,
            reason=reason,
            demonstration=False,
            **details,
        )
    )


@transaction.atomic
@sensitive_variables()
def _record_patient(
    *, actor, identifiers, confirm_duplicates, confirmation, reason, demonstration, **details
):
    """create_patient's work: the id of the patient recorded. `demonstration` marks an invented
    patient of the demonstration seed (patients.seed), the only caller that sets it; it never
    changes (migration 0002)."""
    _read_committed()
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    demonstration = _flag("demonstration", demonstration)
    reason = _optional_reason(reason)
    typed = _details(details, partial=False)
    given = _given(identifiers)
    actor = _held(actor, require_patient_keeper)
    hold_identifiers()  # before anything is read (module docstring)
    systems = {None: None}
    for system_id in sorted({row[3] for row in given if row[3] is not None}):
        systems[system_id] = _held_system(system_id)
    schemes = {}
    for scheme_id in sorted({row[0] for row in given}):
        schemes[scheme_id] = _held_scheme(scheme_id)
    sex = _held_sex(typed.pop("sex"))
    patient = Patient(created_by=actor, sex=sex, is_demonstration=demonstration, **typed)
    _check_patient(patient)
    new, seen = [], {}
    for scheme_id, issuer, value, system_id in given:
        identifier = _identifier(patient, schemes[scheme_id], issuer, value, systems[system_id])
        # Twice as PatientIdentifierQuerySet.same_number has it: one system, or either names none.
        named = seen.setdefault((scheme_id, identifier.issuer_key, identifier.value_key), set())
        if named and (system_id is None or named & {None, system_id}):
            raise ValidationError({"value": TWICE})
        named.add(system_id)
        new.append(identifier)
    if not patient.family_name and not new:
        raise ValidationError({"family_name": NAME_OR_IDENTIFIER})
    holders = _check_duplicates(actor, new, confirm=confirm_duplicates, token=confirmation)
    patient.number = format_number(next_number(PatientNumberCounter))
    patient.save()
    record_event(
        actor=actor, action="patient.created", obj=patient, after=_audited(patient), reason=reason
    )
    for identifier in new:
        identifier.patient = patient
        identifier.created_by = actor
        identifier.save()
        _record_identifier(
            actor,
            identifier,
            "patient_identifier.added",
            confirmed=_confirmed_of(holders, identifier),
        )
    return patient.pk


@sensitive_variables()  # outermost too: the transaction's own frame holds the arguments
@transaction.atomic
@sensitive_variables()
def update_patient(*, actor, patient_id, expected_revision, reason, **details):
    """Correct a patient's details (those of DETAIL_FIELDS given), with a reason, and return its
    facts. Shows them, so it needs the permission as well as the role. A change that changes
    nothing is refused; the history lists the fields that changed, never their values, and the
    details as they stood before are kept, marked, in a PatientCorrection of the revision the
    change makes, with the sex value's name as it read then."""
    require_patient_corrector(actor)  # who asks, before the reason and before anything is locked
    _read_committed()
    reason = _reason(reason)
    patient_id = _pk(patient_id, Patient, "patient")
    expected_revision = _revision(expected_revision)
    typed = _details(details, partial=True)
    actor = _held(actor, require_patient_corrector)
    sex_id = typed.pop("sex", None)
    current_sex = Patient.objects.filter(pk=patient_id).values_list("sex_id", flat=True).first()
    sex = _held_sex(sex_id, current=current_sex) if sex_id is not None else None
    patient = (
        Patient.objects.select_for_update(of=("self",)).select_related("sex").get(pk=patient_id)
    )
    if patient.revision != expected_revision:
        raise ValidationError(PATIENT_CHANGED)
    if patient.merged_into_id is not None:
        raise ValidationError(MERGED_STAYS_INACTIVE)
    if sex is not None and not sex.is_active and sex.pk != patient.sex_id:
        # The value read before the patient was locked was changed meanwhile.
        raise ValidationError({"sex": SEX_NOT_OFFERED})
    before = _audited(patient)
    stored = {name: getattr(patient, name) for name in DETAIL_FIELDS if name != "sex"}
    stored_sex = patient.sex_id
    stored_sex_name = patient.sex.name if patient.sex_id else ""
    for name, value in typed.items():
        setattr(patient, name, value)
    if sex is not None:
        patient.sex = sex
    _check_patient(patient, stored_birth_date=stored["birth_date"], recording=False)
    changed = [name for name in stored if getattr(patient, name) != stored[name]]
    if patient.sex_id != stored_sex:
        changed.append("sex")
    if not changed:
        raise ValidationError(NO_CHANGE)
    if not patient.family_name and not _active_identifiers(patient.pk):
        raise ValidationError({"family_name": NAME_OR_IDENTIFIER})
    patient.revision += 1
    patient.save()
    PatientCorrection.objects.create(
        patient=patient,
        revision=patient.revision,
        changed=sorted(changed),
        sex_id=stored_sex,
        sex_name=stored_sex_name,
        corrected_by=actor,
        **stored,
    )
    after = _audited(patient)
    after["changed"] = sorted(changed)
    record_event(
        actor=actor,
        action="patient.updated",
        obj=patient,
        before=before,
        after=after,
        reason=reason,
    )
    return _patient_facts(patient.pk)


@sensitive_variables()  # outermost too: the transaction's own frame holds the arguments
@transaction.atomic
@sensitive_variables()
def set_patient_status(
    *,
    actor,
    patient_id,
    expected_revision,
    is_active,
    reason,
    confirm_duplicates=False,
    confirmation="",
):
    """Deactivate or reactivate a patient, with a reason, and return its facts. A deactivated
    patient stays readable and keeps its number and identifiers. Reactivating one whose active
    identifiers another active patient now holds asks for confirmation, as recording them would."""
    require_patient_keeper(actor)
    _read_committed()
    reason = _reason(reason)
    is_active = _flag("is_active", is_active)
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    patient_id = _pk(patient_id, Patient, "patient")
    expected_revision = _revision(expected_revision)
    actor = _held(actor, require_patient_keeper)
    hold_identifiers()
    patient = (
        Patient.objects.select_for_update(of=("self",)).select_related("sex").get(pk=patient_id)
    )
    if patient.revision != expected_revision:
        raise ValidationError(PATIENT_CHANGED)
    if patient.merged_into_id is not None:
        raise ValidationError(MERGED_STAYS_INACTIVE)
    if patient.is_active == is_active:
        raise ValidationError(NO_CHANGE)
    holders = {}
    if is_active:
        holders = _check_duplicates(
            actor,
            list(patient.identifiers.filter(is_active=True).order_by("pk")),
            patient=patient,
            confirm=confirm_duplicates,
            token=confirmation,
        )
    before = _audited(patient)
    patient.is_active = is_active
    patient.revision += 1
    patient.save()
    after = _audited(patient)
    if holders:
        after["confirmed_duplicate_of"] = sorted(
            {holder.pk for found in holders.values() for holder in found}
        )
    record_event(
        actor=actor,
        action="patient.reactivated" if is_active else "patient.deactivated",
        obj=patient,
        before=before,
        after=after,
        reason=reason,
    )
    return _patient_facts(patient.pk)


# --- Identifiers --------------------------------------------------------------------------------


@sensitive_variables()  # outermost too: the transaction's own frame holds the arguments
@transaction.atomic
@sensitive_variables()
def add_identifier(
    *,
    actor,
    patient_id,
    scheme,
    value,
    issuer="",
    system=None,
    confirm_duplicates=False,
    confirmation="",
):
    """Add an identifier to an active patient: an active patient scheme (an IdentifierScheme or
    its id), an optional issuer, the active external system it comes from (an ExternalSystem or its
    id) or None, and the value as written. Returns its facts (IdentifierFacts). One
    another active patient holds under the same scheme raises DuplicateIdentifier unless confirmed
    (_check_duplicates); one the patient holds already (held_already) is refused."""
    require_patient_keeper(actor)
    _read_committed()
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    patient_id = _pk(patient_id, Patient, "patient")
    scheme_id = _pk(scheme, IdentifierScheme, "scheme")
    system_id = _pk(system, ExternalSystem, "system", optional=True)
    actor = _held(actor, require_patient_keeper)
    hold_identifiers()
    system = _held_system(system_id)
    scheme = _held_scheme(scheme_id)
    share_lock(Patient, [patient_id])
    patient = Patient.objects.get(pk=patient_id)
    if not patient.is_active:
        raise ValidationError(PATIENT_INACTIVE)
    identifier = _identifier(patient, scheme, issuer, value, system)
    _refuse_held(identifier)
    holders = _check_duplicates(
        actor, [identifier], patient=patient, confirm=confirm_duplicates, token=confirmation
    )
    identifier.created_by = actor
    identifier.save()
    _record_identifier(
        actor,
        identifier,
        "patient_identifier.added",
        confirmed=_confirmed_of(holders, identifier),
    )
    return _identifier_facts(identifier)


@sensitive_variables()
def _held_identifier(identifier_id, *, scheme_refused=None):
    """The identifier, its patient and its scheme, locked in the module's order (the caller holds
    the account and the identifier lock): the scheme FOR SHARE when `scheme_refused` (a retired
    one refused with that message), the patient FOR SHARE, the identifier FOR UPDATE. The
    patient changes only under the same identifier lock. These ids are read first to be
    locked in order, then the identifier itself is read under its own lock."""
    ids = (
        PatientIdentifier.objects.filter(pk=identifier_id)
        .values_list("patient_id", "scheme_id")
        .first()
    )
    if ids is None:
        raise PatientIdentifier.DoesNotExist
    patient_id, scheme_id = ids
    scheme = _held_scheme(scheme_id, refused=scheme_refused) if scheme_refused else None
    share_lock(Patient, [patient_id])
    patient = Patient.objects.get(pk=patient_id)
    if patient.merged_into_id is not None:
        raise ValidationError(MERGED_STAYS_INACTIVE)
    identifier = (
        PatientIdentifier.objects.select_for_update(of=("self",))
        .select_related("scheme")
        .get(pk=identifier_id)
    )
    return identifier, patient, scheme


@sensitive_variables()  # outermost too: the transaction's own frame holds the arguments
@transaction.atomic
@sensitive_variables()
def set_identifier_status(
    *,
    actor,
    identifier_id,
    expected_revision,
    is_active,
    reason,
    confirm_duplicates=False,
    confirmation="",
):
    """Deactivate or reactivate an identifier, with a reason, and return its facts. Shows it, so
    it needs the permission as well as the role. Reactivating needs an active patient and an
    active scheme, and asks for confirmation when another active patient holds the same identifier.
    A patient recorded without a family name keeps at least one active identifier: to correct its
    only one, use correct_identifier."""
    require_patient_corrector(actor)
    _read_committed()
    reason = _reason(reason)
    is_active = _flag("is_active", is_active)
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    identifier_id = _pk(identifier_id, PatientIdentifier, "identifier")
    expected_revision = _revision(expected_revision)
    actor = _held(actor, require_patient_corrector)
    hold_identifiers()
    identifier, patient, _scheme = _held_identifier(
        identifier_id, scheme_refused=SCHEME_RETIRED if is_active else None
    )
    if identifier.revision != expected_revision:
        raise ValidationError(IDENTIFIER_CHANGED)
    if identifier.is_active == is_active:
        raise ValidationError(NO_CHANGE)
    holders = {}
    if is_active:
        if not patient.is_active:
            raise ValidationError(PATIENT_INACTIVE)
        _refuse_held(identifier)
        holders = _check_duplicates(
            actor,
            [identifier],
            patient=patient,
            subject=identifier,
            confirm=confirm_duplicates,
            token=confirmation,
        )
    elif not patient.family_name and not _active_identifiers(patient.pk, exclude=identifier.pk):
        raise ValidationError(LAST_IDENTIFIER)
    before = _identifier_state(identifier)
    identifier.is_active = is_active
    identifier.revision += 1
    identifier.save()
    _record_identifier(
        actor,
        identifier,
        "patient_identifier.reactivated" if is_active else "patient_identifier.deactivated",
        before=before,
        confirmed=_confirmed_of(holders, identifier),
        reason=reason,
    )
    return _identifier_facts(identifier)


@sensitive_variables()  # outermost too: the transaction's own frame holds the arguments
@transaction.atomic
@sensitive_variables()
def correct_identifier(
    *,
    actor,
    identifier_id,
    expected_revision,
    value,
    issuer,
    reason,
    system=KEEP,
    confirm_duplicates=False,
    confirmation="",
):
    """Correct how an active identifier is written, its value, its issuer or the external system it
    comes from (`system`: an ExternalSystem or its id, None for no system; left out, it stays), with
    a reason: the identifier is deactivated and its replacement, under the same scheme, added in one
    change, so a patient recorded by that identifier alone stays identified, and a correction of
    punctuation, spacing or letter case (the same identifier as compared) is possible. The original
    row stays, with the reason; the replacement's history names it. Shows the identifier, so it
    needs the permission as well as the role. Returns the replacement's facts.

    The replacement names an active system, or the one the identifier has even if retired since. The
    patient must not hold a replacement that is another identifier (_identity) already
    (held_already). Another
    active patient holding a changed value asks for confirmation; the same value as compared was
    confirmed, if at all, when it was recorded, and is not asked about again."""
    require_patient_corrector(actor)
    _read_committed()
    reason = _reason(reason)
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    identifier_id = _pk(identifier_id, PatientIdentifier, "identifier")
    system_id = system if system is KEEP else _pk(system, ExternalSystem, "system", optional=True)
    expected_revision = _revision(expected_revision)
    actor = _held(actor, require_patient_corrector)
    hold_identifiers()
    # The system never changes on a row, so it can be read before the identifier is locked.
    current = (
        PatientIdentifier.objects.filter(pk=identifier_id)
        .values_list("system_id", flat=True)
        .first()
    )
    system = _held_system(current if system_id is KEEP else system_id, current=current)
    old, patient, scheme = _held_identifier(identifier_id, scheme_refused=SCHEME_RETIRED)
    if old.revision != expected_revision:
        raise ValidationError(IDENTIFIER_CHANGED)
    if not old.is_active:
        raise ValidationError(CORRECT_ACTIVE)
    if not patient.is_active:
        raise ValidationError(PATIENT_INACTIVE)
    replacement = _identifier(patient, scheme, issuer, value, system)
    if (replacement.value, replacement.issuer, replacement.system_id) == (
        old.value,
        old.issuer,
        old.system_id,
    ):
        raise ValidationError(NO_CHANGE)
    holders = {}
    if _identity(replacement) != _identity(old):
        _refuse_held(replacement, replacing=old)
        if replacement.value_key != old.value_key:
            holders = _check_duplicates(
                actor,
                [replacement],
                patient=patient,
                subject=old,
                confirm=confirm_duplicates,
                token=confirmation,
            )
    before = _identifier_state(old)
    old.is_active = False
    old.revision += 1
    old.save()
    replacement.created_by = actor
    replacement.save()
    _record_identifier(
        actor,
        old,
        "patient_identifier.corrected",
        before=before,
        reason=reason,
        replaced_by=replacement.pk,
    )
    _record_identifier(
        actor,
        replacement,
        "patient_identifier.added",
        confirmed=_confirmed_of(holders, replacement),
        reason=reason,
        corrects=old.pk,
    )
    return _identifier_facts(replacement)


# --- For the accession of a case (cases.services) ----------------------------------------------


@sensitive_variables()
def hold_identifier_holders(*, actor, identifiers):
    """For a writer that records a new patient inside its own change (accessioning a case): hold,
    until the caller's transaction ends, every other active patient holding one of `identifiers`
    (as create_patient takes them), FOR SHARE by ascending id, by
    this module's matching rule (scheme and matching key, active identifiers of active patients).
    Returns nothing: who holds them is create_patient's to decide, show and confirm.

    The caller's transaction holds the acting account, the patient identifier lock
    (hold_identifiers, taken again here without waiting), the systems, schemes and sex value already
    (steps 1 to 4 of the lock order): these holders are step 5, before anything the caller takes
    after a patient (the case number counter). Keepers only (a supervisor or client services)."""
    _in_write()
    given = _given(identifiers)
    _held(actor, require_patient_keeper)
    hold_identifiers()
    found = set()
    for scheme_id, _issuer, value, _system in given:
        key = identifier_key(value) if isinstance(value, str) else ""
        if key:
            found.update(_holder_ids(scheme_id, key))
    if found:
        share_lock(Patient, sorted(found))


@sensitive_variables()
def hold_case_patient(*, actor, patient_id, collected_on, expected_revision=None):
    """Hold the patient for accession and return its identity, revision, sex and collection-year
    range to the keeper. Only the birth year enters this read. The case insert takes the clinical
    snapshot after receipt validation.

    Inside the caller's READ COMMITTED write transaction, after it holds the acting account (held
    again here without waiting): the patient's sex value FOR SHARE, then the patient FOR SHARE
    (steps 4 and 5 of the lock order), both until the caller commits, so the patient is neither
    deactivated nor corrected before the case that names it commits. Read under those locks, the
    patient must be active, still have that sex value and, when `expected_revision` is given (the
    revision the person chose it at), still be at it; otherwise a ValidationError on "patient".
    Works for a patient the caller recorded earlier in the same transaction."""
    _in_write()
    patient_id = _pk(patient_id, Patient, "patient")
    if expected_revision is not None:
        expected_revision = _revision(expected_revision)
    if isinstance(collected_on, datetime) or not isinstance(collected_on, date):
        raise ValidationError({"collected_on": NOT_A_DATE})
    _held(actor, require_patient_keeper)
    sex_id = Patient.objects.filter(pk=patient_id).values_list("sex_id", flat=True).first()
    if sex_id is None:
        raise ValidationError({"patient": PATIENT_NOT_OFFERED})
    share_lock(SexValue, [sex_id])
    share_lock(Patient, [patient_id])
    row = (
        Patient.objects.filter(pk=patient_id)
        .values(
            "number",
            "revision",
            "is_active",
            "sex_id",
            "sex__name",
            "birth_date_estimated",
            "is_demonstration",
            birth_year_start=TruncYear("birth_date"),
        )
        .first()
    )
    if row is None or not row["is_active"]:
        raise ValidationError({"patient": PATIENT_NOT_OFFERED})
    if row["sex_id"] != sex_id or (
        expected_revision is not None and row["revision"] != expected_revision
    ):
        raise ValidationError({"patient": PATIENT_CHANGED})
    bound = range_upper_years(row["birth_year_start"], collected_on)
    return CasePatient(
        pk=patient_id,
        number=row["number"],
        revision=row["revision"],
        sex_id=row["sex_id"],
        sex=row["sex__name"],
        age_range_upper_years=bound,
        age_estimated=bound is not None and row["birth_date_estimated"],
        is_demonstration=row["is_demonstration"],
    )


# --- Moving a case to another patient (cases.corrections.move_case) ---------------------------

MOVE_SAME_PATIENT = "The case already names this patient. Choose another patient."
MOVE_DEMONSTRATION = (
    "A demonstration case moves only to a demonstration patient, and a laboratory case only to a "
    "patient of the laboratory."
)
CASE_MOVED_AWAY = "patient.case_moved_away"
CASE_MOVED_HERE = "patient.case_moved_here"


@sensitive_variables()
def hold_patients_for_move(
    *, actor, left_id, joined_id, collected_on, left_revision, joined_revision, demonstration
):
    """For moving a case from patient `left_id` to patient `joined_id` (cases.corrections), inside
    the move's READ COMMITTED transaction after it holds the acting account and before it locks
    the case: the joined patient's sex value FOR SHARE, then both patients FOR UPDATE in id order
    (a change of which cases a patient has locks the patients before the case, as a merge will),
    each read under that lock. The patient left must still be at `left_revision` (what the move's
    page showed); the patient joined must be another patient, active, at `joined_revision`, and
    a demonstration record exactly when the case is (`demonstration`). Returns (the patient left,
    the patient joined) as CasePatient facts on `collected_on`: the joined one's sex and age are
    what the case copies. The acting account must be a keeper of patients (a supervisor is)."""
    _in_write()
    left_id = _pk(left_id, Patient, "patient")
    joined_id = _pk(joined_id, Patient, "patient")
    left_revision = _revision(left_revision)
    joined_revision = _revision(joined_revision)
    if type(demonstration) is not bool:
        raise ValidationError({"patient": PATIENT_CHANGED})
    if left_id == joined_id:
        raise ValidationError({"patient": MOVE_SAME_PATIENT})
    current = _held(actor, require_patient_keeper)
    sex_id = Patient.objects.filter(pk=joined_id).values_list("sex_id", flat=True).first()
    if sex_id is None:
        raise ValidationError({"patient": PATIENT_NOT_OFFERED})
    share_lock(SexValue, [sex_id])
    held = list(
        Patient.objects.select_for_update()
        .filter(pk__in=sorted({left_id, joined_id}))
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    if left_id not in held:
        raise ValidationError({"patient": PATIENT_CHANGED})
    left = Patient.objects.filter(pk=left_id).values("number", "revision").first()
    if left["revision"] != left_revision:
        raise ValidationError({"patient": PATIENT_CHANGED})
    # The patient joined, read under its lock before anything else is locked: one changed since the
    # page showed it (its revision, or the sex value locked above) is refused here, so no lock
    # outside the written order is taken for a sex value it changed to (the lock order: the sex
    # value, then the patients).
    now = Patient.objects.filter(pk=joined_id).values("revision", "sex_id", "is_active").first()
    if now is None or not now["is_active"]:
        raise ValidationError({"patient": PATIENT_NOT_OFFERED})
    if now["revision"] != joined_revision or now["sex_id"] != sex_id:
        raise ValidationError({"patient": PATIENT_CHANGED})
    joined = hold_case_patient(
        actor=current,
        patient_id=joined_id,
        collected_on=collected_on,
        expected_revision=joined_revision,
    )
    if joined.is_demonstration is not demonstration:
        raise ValidationError({"patient": MOVE_DEMONSTRATION})
    left_facts = (
        Patient.objects.filter(pk=left_id)
        .values("sex_id", "sex__name", "birth_date_estimated", "is_demonstration")
        .first()
    )
    return (
        CasePatient(
            pk=left_id,
            number=left["number"],
            revision=left["revision"],
            sex_id=left_facts["sex_id"],
            sex=left_facts["sex__name"],
            age_range_upper_years=None,
            age_estimated=False,
            is_demonstration=left_facts["is_demonstration"],
        ),
        joined,
    )


@sensitive_variables()
def record_case_move(*, actor, case_number, case_demonstration, left, joined, reason):
    """The move of case `case_number` in both patients' histories, in the move's transaction: an
    event on the patient left and one on the patient joined (CasePatient facts from
    hold_patients_for_move), each naming the case's number and both patients' numbers, never a
    name, with the reason as written (narrative: its help says not to repeat a patient's
    details)."""
    if not connection.in_atomic_block:
        raise RuntimeError("Record a move in the transaction that makes it.")
    actor = _held(actor, require_patient_keeper)
    reason = _reason(reason)
    moved = {
        "case": case_number,
        "case_demonstration": bool(case_demonstration),
        "from_patient": left.number,
        "from_demonstration": bool(left.is_demonstration),
        "to_patient": joined.number,
        "to_demonstration": bool(joined.is_demonstration),
    }
    record_event(
        actor=actor, action=CASE_MOVED_AWAY, obj=Patient(pk=left.pk), after=moved, reason=reason
    )
    record_event(
        actor=actor, action=CASE_MOVED_HERE, obj=Patient(pk=joined.pk), after=moved, reason=reason
    )
