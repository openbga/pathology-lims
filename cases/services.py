"""Accessioning a case with its specimen parts, and attaching files to a case. Each change holds the
acting account, checks its role on that reading, locks what it decides from, and records an
attributed audit event in the same transaction. Each refuses to run at an isolation stricter than
READ COMMITTED, where a read under a lock would come from a snapshot older than the lock.

Lock order for case work. Every service of every app that works on a case takes, in this order,
those of these locks it needs (rule: a row lock compatible with the holder's still queues behind
an earlier waiter, so two orders can deadlock even with FOR SHARE):

1. the acting account and any account the change names (the receiver), as actors are held
   (accounts.acting.hold_actors: in the order of their gates), then the per-submission
   advisory lock for an accession form retry;
2. when recording a patient or checking an identifier match: the patient identifier lock
   (patients.services.hold_identifiers), then any identifier schemes FOR SHARE by id. For
   either an existing or new patient, hold the chosen sex value FOR SHARE before the patient;
3. the patient rows, by id: FOR SHARE when a case names a patient or a new patient's
   identifier names a duplicate candidate, FOR UPDATE when the change
   changes the patient (a later move or merge locks patients before the case);
4. the client organization, then its site, then the clinician and the clinician's links to the
   organization, FOR SHARE (clients.clinicians takes organizations, sites, the clinician, then
   the link in this order too);
5. the laboratory's reference rows the change names, FOR SHARE, by kind in this order and by id
   within a kind: the case type, the priority, procedures, fixatives (and, for later items,
   stains and their revisions);
6. the case row: FOR UPDATE to change the case or to add a part, a block or a slide to it, FOR
   SHARE to decide from it alone or to add a file to it;
7. its parts in letter order (by sequence), then blocks by id, slides by id, work orders by id,
   then report rows;
8. the number counters last, in the order of their tables' names (core.numbering): the case
   number counter, then the patient number counter.

A reference row's own change (catalog.services, clients.services, clients.clinicians,
patients.services) locks that row FOR UPDATE and waits for no case, so the orders never cross.

Patient information. A case names its patient by id; it copies the patient's sex value and the age
on the collection day. Staff without the capability see a calendar-year age range. Events for
a new patient go through patients.services.create_patient, whose events
withhold its marked fields. The clinician is named by id. Narrative fields (clinical history and
diagnosis) are audited as written; their help says not to repeat a patient's details there.
"""

import datetime
import uuid
from dataclasses import dataclass, replace

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Model
from django.utils import timezone

from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import ROLES, has_role
from attachments.services import attach
from catalog.models import CaseType, Fixative, Priority, Procedure, SexValue
from clients.models import (
    Client,
    ClientSite,
    Clinician,
    ClinicianAffiliation,
    IdentifierScheme,
    identifier_key,
)
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from jobs.locks import share_lock
from patients.models import Patient, PatientIdentifier
from patients.selectors import PatientFacts, find_patients, number_from, patient_by_number
from patients.selectors import case_facts as patient_case_facts
from patients.services import create_patient, hold_identifiers

from .ages import age_range, range_upper_years
from .days import laboratory_date, wall_time
from .models import MAX_PARTS, Case, Part, ReceivedVia, case_label, designator_for
from .numbering import take_number
from .permissions import require_accessioner

# The details a case records besides its type, client, patient and parts, as a person gives them.
DETAIL_FIELDS = (
    "site",
    "ordering_clinician",
    "submitter_reference",
    "priority",
    "collected_on",
    "collected_time",
    "received_at",
    "received_by",
    "received_via",
    "clinical_history",
    "clinical_diagnosis",
    "requisition_codes",
)
TEXT_FIELDS = (
    "submitter_reference",
    "clinical_history",
    "clinical_diagnosis",
    "requisition_codes",
)
PART_FIELDS = (
    "container_label",
    "site_text",
    "laterality",
    "procedure",
    "fixative",
    "containers",
    "pieces",
    "removed_at",
    "fixed_at",
)
PART_TEXT_FIELDS = ("container_label", "site_text")
# What a new patient on the accessioning form gives (patients.services.create_patient's details).
NEW_PATIENT_FIELDS = (
    "family_name",
    "given_names",
    "other_names",
    "birth_date",
    "birth_date_estimated",
    "sex",
)

ISOLATION = "Cases are changed only at READ COMMITTED isolation."
NOT_A_RECORD = "Choose a record from the list."
NOT_TEXT = "Give this as text."
NOT_A_FLAG = "Give true or false."
NOT_A_DATE = "Give a date."
NOT_A_TIME = "Give a time of day."
NOT_AN_INSTANT = "Give a date and time."
NOT_A_NUMBER = "Give a whole number."
ONE_PATIENT = "Choose a patient, or record a new one: not both."
NO_PATIENT = "Choose the patient, or record a new one."
PATIENT_NOT_OFFERED = "Choose an active patient."
CLIENT_INACTIVE = "This organization is inactive. Reactivate it before accessioning its cases."
SITE_NOT_OFFERED = "Choose an active site of this organization."
CLINICIAN_NOT_OFFERED = "Choose an active clinician who works at this organization."
CASE_TYPE_NOT_OFFERED = "Choose an active case type."
PRIORITY_NOT_OFFERED = "Choose an active priority."
PROCEDURE_NOT_OFFERED = "Choose an active procedure."
FIXATIVE_NOT_OFFERED = "Choose an active fixative."
RECEIVER_NOT_STAFF = "Choose an active laboratory account with a role."
VIA_NOT_OFFERED = "Choose how the specimens arrived from the list."
NO_PARTS = "Record at least one part."
TOO_MANY_PARTS = f"A case has at most {MAX_PARTS} parts."
RECEIVED_IN_FUTURE = "This time has not come yet."
COLLECTED_IN_FUTURE = "This day has not come yet."
COLLECTED_AFTER_RECEIPT = "The specimens were collected before they were received."
COLLECTION_TIME_AFTER_RECEIPT = "This time is after the specimens were received."
BORN_AFTER_COLLECTION = (
    "The patient's date of birth is after this collection date. Check both dates."
)
REMOVED_AFTER_RECEIPT = "The tissue was removed before the specimens were received."
FIXED_BEFORE_REMOVED = "The tissue went into fixative after it was removed."
FIXED_IN_FUTURE = "This time has not come yet."


class PartError(ValidationError):
    """Part `index` (from 0, in the order given) was refused; the message dict is the part's."""

    def __init__(self, index, error):
        self.index = index
        self.error = error
        super().__init__(error.error_dict if hasattr(error, "error_dict") else error.messages)


# --- Boundaries ---------------------------------------------------------------------------------


def _read_committed():
    if not at_read_committed():
        raise ValidationError(ISOLATION)


def _flag(name, value):
    if type(value) is not bool:
        raise ValidationError({name: NOT_A_FLAG})
    return value


def _pk(value, model, name, *, optional=False):
    """The id of a record given as a saved instance of `model` or as its id (a real integer); an
    instance of another kind, even one whose id matches, is refused before anything is locked."""
    if value in (None, "") and optional:
        return None
    if isinstance(value, Model):
        if not isinstance(value, model) or type(value.pk) is not int:
            raise ValidationError({name: NOT_A_RECORD})
        return value.pk
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


def _text(name, value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError({name: NOT_TEXT})
    return value.strip()


def _date(name, value, *, optional=False):
    if value is None and optional:
        return None
    if type(value) is not datetime.date:
        raise ValidationError({name: NOT_A_DATE})
    return value


def _time(name, value):
    if value is None:
        return None
    if type(value) is not datetime.time or value.tzinfo is not None:
        raise ValidationError({name: NOT_A_TIME})
    return value.replace(microsecond=0)


def _instant(name, value, *, optional=False):
    """An aware instant, as the database gives it back (UTC), so an unchanged one compares equal."""
    if value is None and optional:
        return None
    if type(value) is not datetime.datetime or timezone.is_naive(value):
        raise ValidationError({name: NOT_AN_INSTANT})
    try:
        utc = value.astimezone(datetime.UTC)
        laboratory_date(utc)
    except (OverflowError, ValueError) as exc:
        raise ValidationError({name: NOT_AN_INSTANT}) from exc
    return utc


def _count(name, value, *, optional=False):
    if value is None and optional:
        return None
    if type(value) is not int:
        raise ValidationError({name: NOT_A_NUMBER})
    return value


def _details(details):
    """The case details as given (DETAIL_FIELDS), typed: records as ids, text stripped."""
    if unknown := set(details) - set(DETAIL_FIELDS):
        raise ValidationError(f"Unknown case details: {', '.join(sorted(unknown))}.")
    typed = {
        "site_id": _pk(details.get("site"), ClientSite, "site", optional=True),
        "ordering_clinician_id": _pk(
            details.get("ordering_clinician"), Clinician, "ordering_clinician", optional=True
        ),
        "priority_id": _pk(details.get("priority"), Priority, "priority"),
        "collected_on": _date("collected_on", details.get("collected_on")),
        "collected_time": _time("collected_time", details.get("collected_time")),
        "received_at": _instant("received_at", details.get("received_at"), optional=True),
        "received_by_id": _pk(details.get("received_by"), User, "received_by", optional=True),
        "received_via": _text("received_via", details.get("received_via")),
    }
    for name in TEXT_FIELDS:
        typed[name] = _text(name, details.get(name))
    return typed


def _part_rows(parts):
    """The parts as given, read once: each a dict of PART_FIELDS, typed."""
    if isinstance(parts, (str, bytes, dict)):
        raise ValidationError({"parts": NO_PARTS})
    rows = []
    for index, row in enumerate(list(parts)):
        if not isinstance(row, dict):
            raise PartError(index, ValidationError("Give each part as its details."))
        if unknown := set(row) - set(PART_FIELDS):
            raise PartError(
                index, ValidationError(f"Unknown part details: {', '.join(sorted(unknown))}.")
            )
        try:
            typed = {
                "container_label": _text("container_label", row.get("container_label")),
                "site_text": _text("site_text", row.get("site_text")),
                "laterality": _text("laterality", row.get("laterality")),
                "procedure_id": _pk(row.get("procedure"), Procedure, "procedure"),
                "fixative_id": _pk(row.get("fixative"), Fixative, "fixative"),
                "containers": _count("containers", row.get("containers", 1)),
                "pieces": _count("pieces", row.get("pieces"), optional=True),
                "removed_at": _instant("removed_at", row.get("removed_at"), optional=True),
                "fixed_at": _instant("fixed_at", row.get("fixed_at"), optional=True),
            }
        except ValidationError as exc:
            raise PartError(index, exc) from exc
        rows.append(typed)
    if not rows:
        raise ValidationError({"parts": NO_PARTS})
    if len(rows) > MAX_PARTS:
        raise ValidationError({"parts": TOO_MANY_PARTS})
    return rows


def _new_patient(new_patient):
    """The new patient's details as patients.services.create_patient takes them, and the ids of
    the identifier schemes and sex value it names (to lock them in this module's order)."""
    if not isinstance(new_patient, dict):
        raise ValidationError({"patient": NO_PATIENT})
    details = dict(new_patient)
    identifiers = []
    for row in list(details.pop("identifiers", ()) or ()):
        if not isinstance(row, (tuple, list)) or len(row) != 3:
            raise ValidationError({"identifier_value": NOT_A_RECORD})
        scheme, issuer, value = row
        identifiers.append((_pk(scheme, IdentifierScheme, "identifier_scheme"), issuer, value))
    if unknown := set(details) - set(NEW_PATIENT_FIELDS):
        raise ValidationError(f"Unknown patient details: {', '.join(sorted(unknown))}.")
    sex_id = _pk(details.get("sex"), SexValue, "sex")
    details["sex"] = sex_id
    birth_date = details.get("birth_date")
    if birth_date is not None:
        _date("birth_date", birth_date)
    return details, identifiers, sex_id


# --- Reading under lock -------------------------------------------------------------------------


def _hold_identifier_holders(identifiers):
    """With identifier ownership stable, hold every duplicate candidate before later case locks."""
    holders = set()
    for scheme, _issuer, value in identifiers:
        if isinstance(value, str):
            holders.update(
                PatientIdentifier.objects.filter(
                    scheme_id=scheme,
                    value_key=identifier_key(value),
                    is_active=True,
                    patient__is_active=True,
                ).values_list("patient_id", flat=True)
            )
    share_lock(Patient, holders)


def _held_patient(patient_id, revision):
    """The chosen patient held FOR SHARE (deactivating or correcting it waits for the case) and
    read under that lock: an active one. Only the columns a case copies are read."""
    # Patient corrections lock the sex value before the patient. If a new sex was
    # committed between our first read and our lock, the picker must be refreshed.
    sex_id = Patient.objects.filter(pk=patient_id).values_list("sex_id", flat=True).first()
    if sex_id is None:
        raise ValidationError({"patient": PATIENT_NOT_OFFERED})
    share_lock(SexValue, [sex_id])
    share_lock(Patient, [patient_id])
    found = (
        Patient.objects.filter(pk=patient_id, is_active=True)
        .only("pk", "revision", "sex_id", "birth_date", "birth_date_estimated")
        .first()
    )
    if found is None:
        raise ValidationError({"patient": PATIENT_NOT_OFFERED})
    if found.sex_id != sex_id or (revision is not None and found.revision != revision):
        raise ValidationError(
            {"patient": "The patient changed. Find and choose the patient again."}
        )
    return found


def _held_directory(client_id, typed, errors):
    """The organization, its site and the clinician (with the clinician's links to it), FOR SHARE
    and read under that lock (step 4). Each must be active, the site the organization's, and the
    clinician linked to the organization (as a whole or at one of its sites) by an active link."""
    share_lock(Client, [client_id])
    client = Client.objects.filter(pk=client_id).first()
    if client is None:
        raise ValidationError({"client": NOT_A_RECORD})
    if not client.is_active:
        errors["client"] = CLIENT_INACTIVE
    site_id = typed["site_id"]
    if site_id is not None:
        share_lock(ClientSite, [site_id])
        site = ClientSite.objects.filter(pk=site_id).values("client_id", "is_active").first()
        if site is None or site["client_id"] != client_id or not site["is_active"]:
            errors["site"] = SITE_NOT_OFFERED
    clinician_id = typed["ordering_clinician_id"]
    if clinician_id is not None:
        share_lock(Clinician, [clinician_id])
        links = list(
            ClinicianAffiliation.objects.filter(
                clinician_id=clinician_id, client_id=client_id
            ).values_list("pk", flat=True)
        )
        share_lock(ClinicianAffiliation, links)
        active = Clinician.objects.filter(pk=clinician_id, is_active=True).exists()
        linked = ClinicianAffiliation.objects.filter(
            pk__in=links, is_active=True, client_id=client_id
        ).exists()
        if not (active and linked):
            errors["ordering_clinician"] = CLINICIAN_NOT_OFFERED
    return client


def _held_reference(model, ids):
    """Reference rows of `model` held FOR SHARE and read under that lock: the ids of those that
    are active (a retirement committed first is seen; one asked later waits for the case)."""
    share_lock(model, ids)
    return set(model.objects.filter(pk__in=ids, is_active=True).values_list("pk", flat=True))


def _check_case(case, errors):
    """The model's checks and the date rules (today in the laboratory's zone)."""
    now = timezone.now()
    received_day = laboratory_date(case.received_at)
    if case.received_at > now:
        errors.setdefault("received_at", RECEIVED_IN_FUTURE)
    if case.collected_on > laboratory_date(now):
        errors.setdefault("collected_on", COLLECTED_IN_FUTURE)
    elif case.collected_on > received_day:
        errors.setdefault("collected_on", COLLECTED_AFTER_RECEIPT)
    elif case.collected_time is not None:
        try:
            collected = wall_time(datetime.datetime.combine(case.collected_on, case.collected_time))
        except ValueError, OverflowError:
            errors["collected_time"] = "Check the collection time in the laboratory's time zone."
        else:
            if collected.astimezone(datetime.UTC) > case.received_at:
                errors["collected_time"] = COLLECTION_TIME_AFTER_RECEIPT
    if case.received_via not in ReceivedVia.values:
        errors.setdefault("received_via", VIA_NOT_OFFERED)
    try:
        case.full_clean(
            exclude=[
                "number",
                "sex_label",
                "case_type",
                "patient",
                "sex_at_collection",
                "client",
                "site",
                "ordering_clinician",
                "priority",
                "received_by",
                "created_by",
                *errors,
            ],
            validate_constraints=False,
        )
    except ValidationError as exc:
        for name, messages in exc.message_dict.items():
            errors.setdefault(name, messages)


def _check_part(index, part, case):
    """A part's own checks, against the case's dates."""
    errors = {}
    now = timezone.now()
    if part.removed_at is not None:
        if part.removed_at > case.received_at:
            errors["removed_at"] = REMOVED_AFTER_RECEIPT
        elif laboratory_date(part.removed_at) < case.collected_on:
            errors["removed_at"] = "Removal cannot precede the collection day in the laboratory."
    if part.fixed_at is not None:
        if part.fixed_at > now:
            errors["fixed_at"] = FIXED_IN_FUTURE
        elif part.removed_at is not None and part.fixed_at < part.removed_at:
            errors["fixed_at"] = FIXED_BEFORE_REMOVED
    try:
        part.full_clean(
            exclude=["case", "procedure", "fixative", "created_by", *errors],
            validate_constraints=False,
        )
    except ValidationError as exc:
        for name, messages in exc.message_dict.items():
            errors.setdefault(name, messages)
    if errors:
        raise PartError(index, ValidationError(errors))


def _copy_patient_facts(case, patient):
    """Copy the clinical age in its appropriate unit, along with the sex as recorded."""
    facts = patient_case_facts(patient, case.collected_on)
    if facts.age is None and patient.birth_date is not None:
        raise ValidationError({"collected_on": BORN_AFTER_COLLECTION})
    case.sex_at_collection_id = facts.sex_id
    case.sex_label = facts.sex
    if facts.age is not None:
        case.age_range_upper_years = range_upper_years(
            case.collected_on.year, patient.birth_date.year
        )
        case.age_value = facts.age.value
        case.age_unit = facts.age.unit
        case.age_estimated = facts.age.estimated


def _attach_scans(actor, case_id, files):
    # Even an uploaded filename may identify a patient. Keep only the inspected extension.
    return attach(
        actor=actor,
        # The attachment writer needs only the owner kind and primary key.
        owner=Case(pk=case_id),
        files=[replace(item, name=f"requisition.{item.extension}") for item in files],
    )


def _audited(case):
    """What the history keeps of a case: its details and number. The patient, organization, site,
    clinician and receiver are named by id; narrative fields as written."""
    state = snapshot(case)
    state["number"] = case.number
    state["received_at"] = case.received_at.isoformat()
    state.update(
        sex_at_collection=case.sex_at_collection_id,
        sex_label=case.sex_label,
        age_range=age_range(case.age_range_upper_years, case.age_estimated),
    )
    return state


def _audited_part(part):
    state = snapshot(part)
    state["designator"] = part.designator
    for name in ("removed_at", "fixed_at"):
        value = getattr(part, name)
        state[name] = value.isoformat() if value is not None else None
    return state


# --- Accessioning -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccessionedCase:
    """The issued case identifier returned to an accession caller, including a form retry."""

    pk: int
    number: str
    year: int
    sequence: int
    is_demonstration: bool

    def __str__(self):
        return case_label(self.number, self.is_demonstration)


def _receipt(case):
    return AccessionedCase(case.pk, case.number, case.year, case.sequence, case.is_demonstration)


def accession_case(**requisition):
    """Return its AccessionedCase identifier, including the original on a form retry."""
    case, _created = accession_receipt(**requisition)
    return case


@transaction.atomic
def accession_receipt(
    *,
    actor,
    client,
    case_type,
    parts,
    patient=None,
    expected_patient_revision=None,
    patient_lookup=None,
    submission_id=None,
    new_patient=None,
    files=(),
    confirm_duplicates=False,
    confirmation="",
    demonstration=False,
    **details,
):
    """Accession a case of `case_type` from organization `client` (records or ids) for `patient`
    (PatientFacts from a picker, an active patient or its id), or for `new_patient`, its details
    (NEW_PATIENT_FIELDS, the sex as a SexValue or its id) with `identifiers` ((scheme, issuer,
    value) triples), recorded here by patients.services.create_patient. `parts` is a list of
    dicts of PART_FIELDS, lettered A, B, C in that order; `files` (attachments.inspection) are the
    requisition scan; `details` are DETAIL_FIELDS. `received_by` defaults to the acting account and
    `received_at` to now. Returns (AccessionedCase, created).

    Pass patient_lookup and expected_patient_revision from a picker to recheck the match.
    A repeated submission_id for this actor and client returns the original case.
    A refused case issues no number. A part's refusal
    raises PartError naming it. An identifier of the new patient that another active patient
    holds raises patients.services.DuplicateIdentifier unless the person confirmed the notice
    (`confirm_duplicates` and its `confirmation` token). `demonstration` marks a case of the
    demonstration seed (cases.seed); it never changes."""
    require_accessioner(actor)  # who asks, before anything is read or locked
    _read_committed()
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    demonstration = _flag("demonstration", demonstration)
    if not isinstance(confirmation, str):
        raise ValidationError({"confirmation": NOT_TEXT})
    client_id = _pk(client, Client, "client")
    case_type_id = _pk(case_type, CaseType, "case_type")
    if isinstance(patient, PatientFacts):
        if expected_patient_revision is None:
            expected_patient_revision = patient.revision
        patient = patient.pk
    patient_id = _pk(patient, Patient, "patient", optional=True)
    if patient_id is not None and new_patient is not None:
        raise ValidationError({"patient": ONE_PATIENT})
    if patient_id is None and new_patient is None:
        raise ValidationError({"patient": NO_PATIENT})
    typed = _details(details)
    rows = _part_rows(parts)
    patient_details = identifiers = sex_id = None
    if new_patient is not None:
        patient_details, identifiers, sex_id = _new_patient(new_patient)
    files = list(files or ())

    receiver_id = typed.pop("received_by_id")
    if receiver_id is None:
        receiver_id = actor.pk
    accounts = {actor.pk: actor}
    if receiver_id not in accounts:
        receiver = User.objects.filter(pk=receiver_id).first()
        if receiver is None:
            raise ValidationError({"received_by": RECEIVER_NOT_STAFF})
        accounts[receiver_id] = receiver
    # 1. The acting account and the receiver.
    readings = {reading.pk: reading for reading in hold_actors(list(accounts.values()))}
    current = readings.get(actor.pk)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_accessioner(current)
    errors = {}
    receiver = readings.get(receiver_id)
    if receiver is None or receiver.client_id is not None or not has_role(receiver, *ROLES):
        errors["received_by"] = RECEIVER_NOT_STAFF
    with scope(list(readings.values())):
        submission_id = submission_id or uuid.uuid4()
        if not isinstance(submission_id, uuid.UUID):
            raise ValidationError("Invalid accession form. Open a new form.")
        # Serialize retries of this particular form before taking any patient or directory lock.
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(%s, %s)", [19573, submission_id.int % (2**31)]
            )
        previous = (
            Case.objects.filter(submission_id=submission_id)
            .only(
                "pk", "number", "year", "sequence", "is_demonstration", "client_id", "created_by_id"
            )
            .first()
        )
        if previous is not None:
            if previous.created_by_id != actor.pk or previous.client_id != client_id:
                raise ValidationError("This accession form is no longer available.")
            return _receipt(previous), False
        if patient_lookup is not None and patient_id is not None:
            # A laboratory number is immutable. For an external identifier the mapping can
            # change between finding the patient and receipt, so hold the patients writer gate.
            if not isinstance(patient_lookup, str) or not patient_lookup:
                raise ValidationError({"patient": NO_PATIENT})
            number = number_from(patient_lookup)
            numbered = patient_by_number(current, number) if number else None
            if numbered is None or numbered.pk != patient_id:
                hold_identifiers()
                matches = find_patients(current, patient_lookup).by_identifier
                if not any(row.pk == patient_id and row.is_active for row in matches):
                    raise ValidationError(
                        {"patient": "The identifier changed. Find the patient again."}
                    )
        # 2. A new patient: the identifier lock, its schemes and its sex value.
        if new_patient is not None:
            hold_identifiers()
            share_lock(IdentifierScheme, [scheme for scheme, _issuer, _value in identifiers])
            share_lock(SexValue, [sex_id])
            _hold_identifier_holders(identifiers)
        # 3. A chosen patient, FOR SHARE.
        chosen = (
            _held_patient(patient_id, expected_patient_revision) if patient_id is not None else None
        )
        # 4. The organization, site and clinician.
        _held_directory(client_id, typed, errors)
        # 5. Reference rows: case type, priority, procedures, fixatives.
        share_lock(CaseType, [case_type_id])
        case_type = CaseType.objects.filter(pk=case_type_id).first()
        if case_type is None or not case_type.is_active:
            errors["case_type"] = CASE_TYPE_NOT_OFFERED
        if not _held_reference(Priority, [typed["priority_id"]]):
            errors["priority"] = PRIORITY_NOT_OFFERED
        procedures = _held_reference(Procedure, [row["procedure_id"] for row in rows])
        fixatives = _held_reference(Fixative, [row["fixative_id"] for row in rows])
        if typed["received_at"] is None:
            typed["received_at"] = timezone.now().astimezone(datetime.UTC)
        case = Case(
            submission_id=submission_id,
            case_type_id=case_type_id,
            client_id=client_id,
            received_by_id=receiver_id,
            created_by=current,
            is_demonstration=demonstration,
            **typed,
        )
        _check_case(case, errors)
        if chosen is not None and "collected_on" not in errors:
            try:
                _copy_patient_facts(case, chosen)
            except ValidationError as exc:
                errors.update(exc.message_dict)
        elif new_patient is not None and "collected_on" not in errors:
            born = patient_details.get("birth_date")
            if born is not None and born > case.collected_on:
                errors["collected_on"] = BORN_AFTER_COLLECTION
        if errors:
            raise ValidationError(errors)
        new_parts = []
        for index, row in enumerate(rows):
            part = Part(
                sequence=index + 1, designator=designator_for(index + 1), created_by=current, **row
            )
            if row["procedure_id"] not in procedures:
                raise PartError(index, ValidationError({"procedure": PROCEDURE_NOT_OFFERED}))
            if row["fixative_id"] not in fixatives:
                raise PartError(index, ValidationError({"fixative": FIXATIVE_NOT_OFFERED}))
            _check_part(index, part, case)
            new_parts.append(part)

        # 8. The number, then the new patient (whose number is taken last, inside
        # create_patient), then the rows.
        case.year, case.sequence, case.number = take_number(case_type.prefix, timezone.now())
        if new_patient is not None:
            recorded = create_patient(
                actor=current,
                identifiers=identifiers,
                confirm_duplicates=confirm_duplicates,
                confirmation=confirmation,
                reason=f"Recorded when case {case.number} was accessioned",
                **patient_details,
            )
            case.patient_id = recorded.pk
            # This transaction owns the new row. The keeper's return value contains display facts.
            _copy_patient_facts(case, _held_patient(recorded.pk, None))
        else:
            case.patient_id = chosen.pk
        case.save()
        record_event(actor=current, action="case.accessioned", obj=case, after=_audited(case))
        for part in new_parts:
            part.case = case
            part.save()
            record_event(actor=current, action="part.added", obj=part, after=_audited_part(part))
        if files:
            _attach_scans(current, case.pk, files)
        return _receipt(case), True


@transaction.atomic
def attach_files(*, actor, case_id, files):
    """Add files (attachments.inspection) to a case after it was accessioned, such as a requisition
    scan made later. The case is held FOR SHARE: its files are added to it, not changed."""
    require_accessioner(actor)
    _read_committed()
    case_id = _pk(case_id, Case, "case")
    files = list(files or ())
    if not files:
        raise ValidationError({"files": "Choose at least one file."})
    readings = hold_actors([actor])
    current = readings[0] if readings else None
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_accessioner(current)
    with scope(readings):
        if not share_lock(Case, [case_id]):
            raise ValidationError({"case": NOT_A_RECORD})
        return _attach_scans(current, case_id, files)


@dataclass(frozen=True, slots=True)
class LockedCase:
    pk: int
    revision: int
    status: str | None


@dataclass(frozen=True, slots=True)
class LockedPart:
    pk: int
    case_id: int
    sequence: int
    designator: str
    revision: int


def lock_case_parts(*, actor, case_id, part_ids=None):
    """Inside a case mutation's transaction, lock its case first, then its parts in letter order.

    The caller holds the actor and any earlier locks described above and checks its own mutation
    role. This helper checks case read scope. If supplied, every requested part must belong to
    this case. Returns a LockedCase and a list of LockedPart in sequence order. Use the part's
    pk for foreign-key writes and case_facts for display. An empty selection locks only the case.
    Locks last through the caller's commit.
    """
    from .selectors import readable_cases
    from .status import with_status

    if not connection.in_atomic_block:
        raise RuntimeError("Lock the case within the transaction that changes it.")
    _read_committed()
    scope = readable_cases(actor)
    pk = _pk(case_id, Case, "case")
    scoped_case = scope.filter(pk=pk)
    case = scoped_case.select_for_update().values("pk", "revision").first()
    if case is None:
        raise ValidationError({"case": "Choose a case you may open."})
    parts = Part.objects.filter(case_id=pk).order_by("sequence").select_for_update()
    wanted = None
    if part_ids is not None:
        wanted = {_pk(item, Part, "parts") for item in part_ids}
        parts = parts.filter(pk__in=wanted)
    locked = [
        LockedPart(*row)
        for row in parts.values_list("pk", "case_id", "sequence", "designator", "revision")
    ]
    if wanted is not None and len(locked) != len(wanted):
        raise ValidationError({"parts": "Choose parts of this case."})
    # At READ COMMITTED, read the status in a fresh statement after acquiring the case lock.
    status = with_status(scoped_case).values_list("status", flat=True).get()
    return LockedCase(pk, case["revision"], status), locked
