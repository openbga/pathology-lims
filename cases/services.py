"""Accessioning a case with its specimen parts, and attaching files to a case. Each change holds the
acting account, checks its role on that reading, locks what it decides from, and records an
attributed audit event in the same transaction. Each refuses to run at an isolation stricter than
READ COMMITTED, where a read under a lock would come from a snapshot older than the lock.

Lock order for case work. Every service of every app that works on a case takes, in this order,
those of these locks it needs (rule: a row lock compatible with the holder's still queues behind
an earlier waiter, so two orders can deadlock even with FOR SHARE):

1. the acting account and any account the change names (the receiver), as actors are held
   (accounts.acting.hold_actors: in the order of their gates), then the per-submission
   advisory lock for an accession form retry, then the portal order the case is accessioned
   from or linked to, FOR UPDATE (portal_orders.accession, portal_orders.linking), then the
   outage list and its paper receipt, FOR UPDATE (outages.accession; outages.services takes
   them after the accounts too);
2. when recording a patient or checking an identifier match: the patient identifier lock
   (patients.services.hold_identifiers), then any external systems and
   identifier schemes FOR SHARE by id. For
   either an existing or new patient, hold the chosen sex value FOR SHARE before the patient.
   A sign-out takes the identifier lock in shared mode, then the schemes of the patient's
   identifiers FOR SHARE by id (reports.content.hold_sources);
3. the patient rows, by id: FOR SHARE when a case names a patient or a new patient's
   identifier names a duplicate candidate, FOR UPDATE when the change
   changes the patient (a move, cases.corrections, and a later merge lock both patients, by id,
   before the case); a sign-out then holds the patient's active identifiers FOR SHARE by id;
4. the client organization, then its site, then the clinician and the clinician's links to the
   organization, FOR SHARE (clients.clinicians takes organizations, sites, the clinician, then
   the link in this order too);
5. the laboratory's reference rows the change names, FOR SHARE, by kind in this order and by id
   within a kind: the case type, the priority, procedures, fixatives, specimen types, clinical tests
   (and, for later items, stains and their revisions). Consultation intake then holds its internal
   location. A sign-out holds the laboratory's profile row (core.Lab);
6. the case row: FOR UPDATE to change the case or to add a part, a block or a slide to it, FOR
   SHARE to decide from it alone or to add a file to it;
7. its parts in letter order (by sequence), then blocks by id, slides by id, work orders by id
   (a sign-out holds the gross photographs of the case's parts FOR SHARE by id here instead:
   histology.checking.histology_work), then the case's assignments by sequence
   (signout.services), its diagnosis drafts by id and their part links by id
   (signout.diagnosis), then report rows (reports.services). A clinical case's test orders come
   after its parts (clinical.services);
8. the number counters last, in the order of their tables' names (core.numbering): the case
   number counter, then the patient number counter.

A reference row's own change (catalog.services, clients.services, clients.clinicians,
patients.services) locks that row FOR UPDATE and waits for no case, so the orders never cross.

A closed case takes no work. A case that has reached a stage registered closed
(cases.status.closed(): Cancelled, Signed out) is refused in one place, `refuse_closed`, with
CLOSED naming the stage, code "closed" and the stage's code as the error's `stage` parameter, so a
caller that says it in its own words (signout: cancelled, or past review) keys on the code and
the stage, never on the text. Every change of a case's histology (grossing, blocks, photographs,
slides, preparations, staining, checking, rejections, send-backs), its assignment and its
diagnosis drafts takes the case row through `lock_case_parts`, which refuses a closed case right
after the case lock; the files of a case and of its grossing are added and withdrawn under the
case's share lock through the same refusal (cases.apps, histology.apps: `changeable`). A form
opened before the case closed is refused so when it is posted. The one writer that decides a
case's stage itself, the sign-out that closes it (reports.services), asks for the lock with
`open_only=False` and refuses every stage but Ready for review on its own.

A clinical case takes no tissue work. Its parts are specimens for clinical tests, so
`lock_case_parts` refuses it (CLINICAL_CASE, code "clinical") to every change that does not say it
serves clinical cases too (`clinical=True`: corrections, custody, container labels, requisition
problems, calls and reports).

Patient information. A case names its patient by id; it copies the patient's sex value and the age
on the collection day. Every ordinary read shows the calendar-year age range. Events for
a new patient go through patients.services.create_patient, whose events
withhold its marked fields. The clinician is named by id. Narrative fields (clinical history and
diagnosis) are audited as written; their help says not to repeat a patient's details there.
"""

import datetime
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Model
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import ROLES, has_role
from attachments.services import attach
from catalog.models import (
    CaseKind,
    CaseType,
    Fixative,
    Priority,
    Procedure,
    SexValue,
    SpecimenType,
)
from clients.models import (
    Client,
    ClientSite,
    Clinician,
    ClinicianAffiliation,
    IdentifierScheme,
)
from core.audit import record_event, snapshot
from core.concurrency import at_read_committed
from external_systems.models import ExternalSystem
from jobs.locks import share_lock
from patients.ages import age_range
from patients.models import Patient
from patients.selectors import PatientFacts, find_patients, number_from, patient_by_number
from patients.services import (
    create_patient,
    hold_case_patient,
    hold_identifier_holders,
    hold_identifiers,
)

from . import stages
from .days import laboratory_date, wall_time
from .models import (
    MAX_PARTS,
    Case,
    ClinicalSpecimen,
    Part,
    ReceivedVia,
    case_label,
    designator_for,
)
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
# What a part of a clinical case records: its specimen type (ClinicalSpecimen) and these.
SPECIMEN_FIELDS = ("specimen_type", "site_text", "container_label", "containers")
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
CLIENT_INACTIVE = "This organization is inactive. Reactivate it before accessioning its cases."
SITE_NOT_OFFERED = "Choose an active site of this organization."
CLINICIAN_NOT_OFFERED = "Choose an active clinician who works at this organization."
CASE_TYPE_NOT_OFFERED = "Choose an active case type."
GYNECOLOGY_ROUTE_CHANGED = "The case type changed. Review the gynecologic fields and save again."
GYNECOLOGY_ONLY = "Gynecologic history and preparations require a gynecologic case type."
PRIORITY_NOT_OFFERED = "Choose an active priority."
PROCEDURE_NOT_OFFERED = "Choose an active procedure."
FIXATIVE_NOT_OFFERED = "Choose an active fixative."
SPECIMEN_TYPE_NOT_OFFERED = "Choose an active specimen type."
SPECIMEN_TYPE_HAS_ORDERS = (
    "Tests ordered on this specimen are not performed on {type}, as ordered: {tests}. "
    "Cancel those orders first."
)
SPECIMENS_REQUIRED = "A clinical case type needs a specimen type for each part."
SPECIMENS_ONLY_CLINICAL = "Specimen types need a clinical pathology case type."
CLINICAL_CASE = "This step is not part of clinical pathology cases. Nothing was saved."
RECEIVER_NOT_STAFF = "Choose an active laboratory account with a role."
VIA_NOT_OFFERED = "Choose how the specimens arrived from the list."
NO_PARTS = "Record at least one part."
TOO_MANY_PARTS = f"A case has at most {MAX_PARTS} parts."
RECEIVED_IN_FUTURE = "This time has not come yet."
COLLECTED_IN_FUTURE = "This day has not come yet."
COLLECTED_AFTER_RECEIPT = "The specimens were collected before they were received."
COLLECTION_TIME_AFTER_RECEIPT = "This time is after the specimens were received."
REMOVED_AFTER_RECEIPT = "The tissue was removed before the specimens were received."
# The words a cancelled case's pages say (signout.diagnosis keys on the refusal's stage for them).
CANCELLED = "This case was cancelled. Nothing more is recorded on it."
FIXED_BEFORE_REMOVED = "The tissue went into fixative after it was removed."
FIXED_IN_FUTURE = "This time has not come yet."
CLOSED = "This case is closed: it is {status}, so it takes no more work. Nothing was saved."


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


def _specimen_row(row):
    return {
        "container_label": _text("container_label", row.get("container_label")),
        "site_text": _text("site_text", row.get("site_text")),
        "containers": _count("containers", row.get("containers", 1)),
        "specimen_type_id": _pk(row.get("specimen_type"), SpecimenType, "specimen_type"),
    }


def _part_rows(parts, *, outside=False):
    """The parts as given, read once: each a dict of PART_FIELDS, or of SPECIMEN_FIELDS for a
    clinical case, typed."""
    if isinstance(parts, (str, bytes, dict)):
        raise ValidationError({"parts": NO_PARTS})
    parts = list(parts)
    # One specimen type makes it a clinical accession: every part must then have one.
    clinical = not outside and any("specimen_type" in row for row in parts if isinstance(row, dict))
    rows = []
    for index, row in enumerate(parts):
        if not isinstance(row, dict):
            raise PartError(index, ValidationError("Give each part as its details."))
        if unknown := set(row) - set(SPECIMEN_FIELDS if clinical else PART_FIELDS):
            raise PartError(
                index, ValidationError(f"Unknown part details: {', '.join(sorted(unknown))}.")
            )
        try:
            typed = (
                _specimen_row(row)
                if clinical
                else {
                    "container_label": _text("container_label", row.get("container_label")),
                    "site_text": _text("site_text", row.get("site_text")),
                    "laterality": _text("laterality", row.get("laterality")),
                    "procedure_id": _pk(
                        row.get("procedure"), Procedure, "procedure", optional=outside
                    ),
                    "fixative_id": _pk(row.get("fixative"), Fixative, "fixative", optional=outside),
                    "containers": _count(
                        "containers",
                        row.get("containers", None if outside else 1),
                        optional=outside,
                    ),
                    "pieces": _count("pieces", row.get("pieces"), optional=True),
                    "removed_at": _instant("removed_at", row.get("removed_at"), optional=True),
                    "fixed_at": _instant("fixed_at", row.get("fixed_at"), optional=True),
                }
            )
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
    the identifier schemes, external systems and sex value it names (to lock them in this module's
    order)."""
    if not isinstance(new_patient, dict):
        raise ValidationError({"patient": NO_PATIENT})
    details = dict(new_patient)
    identifiers = []
    for row in list(details.pop("identifiers", ()) or ()):
        if not isinstance(row, (tuple, list)) or len(row) not in (3, 4):
            raise ValidationError({"identifier_value": NOT_A_RECORD})
        scheme, issuer, value, *system = row
        # Without a system the row keeps its three parts, as an accession saved earlier signed it
        # (consultations.intake.submission_digest).
        identifiers.append(
            (
                _pk(scheme, IdentifierScheme, "identifier_scheme"),
                issuer,
                value,
                *(_pk(pk, ExternalSystem, "identifier_system") for pk in system if pk is not None),
            )
        )
    if unknown := set(details) - set(NEW_PATIENT_FIELDS):
        raise ValidationError(f"Unknown patient details: {', '.join(sorted(unknown))}.")
    sex_id = _pk(details.get("sex"), SexValue, "sex")
    details["sex"] = sex_id
    birth_date = details.get("birth_date")
    if birth_date is not None:
        _date("birth_date", birth_date)
    return details, identifiers, sex_id


# --- Reading under lock -------------------------------------------------------------------------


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
    """The model's checks and the date rules (today in the laboratory's zone). A column the case was
    read without (a correction defers the clinical age it does not change) is not checked, so the
    check never reads it."""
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
                *case.get_deferred_fields(),
            ],
            validate_constraints=False,
        )
    except ValidationError as exc:
        for name, messages in exc.message_dict.items():
            errors.setdefault(name, messages)


def _check_part(index, part, case, skip=(), *, outside=False, clinical=False):
    """A part's own checks, against the case's dates; fields in `skip` are not checked (a
    correction that leaves the container label as it is does not read it). A consultation's part
    and a clinical specimen may leave the site out."""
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
    if (outside or clinical) and not part.site_text:
        skip = (*skip, "site_text")
    if outside and part.containers is None:
        skip = (*skip, "containers")
    try:
        part.full_clean(
            exclude=["case", "procedure", "fixative", "created_by", *errors, *skip],
            validate_constraints=False,
        )
    except ValidationError as exc:
        for name, messages in exc.message_dict.items():
            errors.setdefault(name, messages)
    if errors:
        raise PartError(index, ValidationError(errors))


def _copy_patient_facts(case, facts):
    """Keep the collection facts from the patient held by the accession writer."""
    case.patient_id = facts.pk
    case.sex_at_collection_id = facts.sex_id
    case.sex_label = facts.sex
    case.age_range_upper_years = facts.age_range_upper_years
    case.age_estimated = facts.age_estimated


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


@sensitive_variables()
def _gynecology_input(values, part_count):
    from cytology.gynecology import PREPARATION_CHOICES
    from cytology.gynecology import TEXT_FIELDS as HISTORY_FIELDS

    if not isinstance(values, Mapping) or values.keys() - {
        *HISTORY_FIELDS,
        "other_history",
        "preparations",
    }:
        raise ValidationError({"gynecology": "Use the supported gynecologic history fields."})
    methods = values.get("preparations")
    if (
        not isinstance(methods, Sequence)
        or isinstance(methods, (str, bytes, bytearray))
        or len(methods) != part_count
    ):
        raise ValidationError({"gynecology": "Give the preparation for each part in order."})
    choices = dict(PREPARATION_CHOICES)
    for index, method in enumerate(methods):
        if not isinstance(method, str) or method not in choices:
            raise PartError(
                index, ValidationError({"preparation": "Choose Conventional or Liquid-based."})
            )
    return {**values, "preparations": tuple(methods)}


@transaction.atomic
@sensitive_variables()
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
    deficiency=None,
    oral_requested_at=None,
    gynecology=None,
    expected_gynecologic=None,
    consultation=None,
    portal_order=None,
    paper_receipt=None,
    **details,
):
    """Accession a case of `case_type` from organization `client` (records or ids) for `patient`
    (PatientFacts from a picker, an active patient or its id), or for `new_patient`, its details
    (NEW_PATIENT_FIELDS, the sex as a SexValue or its id) with `identifiers` (as create_patient
    takes them), recorded here by patients.services.create_patient. `parts` is a list of dicts of
    PART_FIELDS (of SPECIMEN_FIELDS for a clinical case type), lettered A, B, C in that order;
    `files` (attachments.inspection) are the
    requisition scan; `details` are DETAIL_FIELDS. `received_by` defaults to the acting account and
    `received_at` to now. Returns (AccessionedCase, created).

    Optionally record a deficiency (part_sequence 1 = A, or None for the case) or
    oral_requested_at with the new case. A retry records neither twice.
    Gynecologic accessions may also record the clinical history answers and other_history
    from cytology.gynecology.record_history, with preparations given as a sequence in part
    order. Omit gynecology to leave history unrecorded. Pass expected_gynecologic from
    the form's selected case type to detect a route change under the case type lock.
    Pass patient_lookup and expected_patient_revision from a picker to recheck the match.
    A new consultation requires a reviewed source and item roster (consultations.intake).
    Pass portal_order (its id) to accession the case from an order of this client. The actor
    then also needs Can view patient information, having compared the patient with the order.
    Pass paper_receipt (its id) to accession the case of an unmatched paper receipt. The case's
    received_by and received_at are then the receipt's.
    A repeated submission_id for this actor and client returns the original case. For an
    outside consultation the complete request must also match the original receipt.
    A refused case issues no number. A part's refusal
    raises PartError naming it. An identifier of the new patient that another active patient
    holds raises patients.services.DuplicateIdentifier unless the person confirmed the notice
    (`confirm_duplicates` and its `confirmation` token). `demonstration` marks a case of the
    demonstration seed (cases.seed); it never changes."""
    from consultations import intake as outside_intake
    from outages import accession as paper_receipts
    from portal_orders import accession as orders

    require_accessioner(actor)  # who asks, before anything is read or locked
    _read_committed()
    confirm_duplicates = _flag("confirm_duplicates", confirm_duplicates)
    demonstration = _flag("demonstration", demonstration)
    if expected_gynecologic is not None:
        _flag("expected_gynecologic", expected_gynecologic)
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
    outside = consultation is not None
    rows = _part_rows(parts, outside=outside)
    clinical = "specimen_type_id" in rows[0]
    if outside:
        typed["submitter_reference"] = outside_intake.outside_number(
            details.get("submitter_reference")
        )
        consultation = outside_intake.prepare(consultation, rows)
    patient_details = identifiers = sex_id = None
    if new_patient is not None:
        patient_details, identifiers, sex_id = _new_patient(new_patient)
    files = list(files or ())

    receiver_id = typed.pop("received_by_id")
    if receiver_id is None:
        receiver_id = actor.pk
    digest = None
    if outside:
        digest = outside_intake.submission_digest(
            files=files,
            consultation=consultation,
            details=typed,
            receiver=receiver_id,
            client=client_id,
            case_type=case_type_id,
            parts=rows,
            patient=patient_id,
            expected_patient_revision=expected_patient_revision,
            patient_lookup=patient_lookup,
            new_patient=patient_details,
            identifiers=identifiers,
            confirmation=confirmation,
            confirm_duplicates=confirm_duplicates,
            demonstration=demonstration,
            deficiency=deficiency,
            oral_requested_at=oral_requested_at,
            gynecology=gynecology,
            expected_gynecologic=expected_gynecologic,
        )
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
    if outside:
        # The consultation source trigger needs the writer FOR SHARE NOWAIT.
        share_lock(User, [current.pk])
    require_accessioner(current)
    errors = {}
    receiver = readings.get(receiver_id)
    if receiver is None or receiver.client_id is not None or not has_role(receiver, *ROLES):
        # A paper receipt was checked when it was entered, and `paper_receipts.hold` below refuses
        # any other receiver: the person it names may have left the laboratory's roles since. The
        # database still requires a receiver with a role for outside material.
        if paper_receipt is None:
            errors["received_by"] = RECEIVER_NOT_STAFF
        elif outside:
            errors["received_by"] = paper_receipts.RECEIVER_LEFT
    with scope(list(readings.values())):
        if submission_id is None:
            submission_id = uuid.uuid4()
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
            outside_intake.check_retry(previous.pk, digest)
            return _receipt(previous), False
        order = orders.hold(current, portal_order, client_id) if portal_order is not None else None
        receipt = (
            paper_receipts.hold(
                paper_receipt, received_by=receiver_id, received_at=typed["received_at"]
            )
            if paper_receipt is not None
            else None
        )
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
        # 2. A new patient: the identifier lock, its external systems, schemes and sex value.
        if new_patient is not None:
            hold_identifiers()
            share_lock(ExternalSystem, [system for row in identifiers for system in row[3:]])
            share_lock(IdentifierScheme, [row[0] for row in identifiers])
            share_lock(SexValue, [sex_id])
            hold_identifier_holders(actor=current, identifiers=identifiers)
        # 3. A chosen patient, FOR SHARE.
        chosen = (
            hold_case_patient(
                actor=current,
                patient_id=patient_id,
                collected_on=typed["collected_on"],
                expected_revision=expected_patient_revision,
            )
            if patient_id is not None
            else None
        )
        # 4. The organization, site and clinician.
        _held_directory(client_id, typed, errors)
        # 5. Reference rows: case type, priority, procedures, fixatives, specimen types.
        share_lock(CaseType, [case_type_id])
        case_type = CaseType.objects.filter(pk=case_type_id).first()
        if case_type is None or not case_type.is_active:
            errors["case_type"] = CASE_TYPE_NOT_OFFERED
        else:
            is_gynecologic = case_type.kind == CaseKind.GYN_CYTOLOGY
            if order is not None and case_type.kind != CaseKind.SURGICAL:
                errors["case_type"] = orders.SURGICAL_ONLY
            elif outside != (case_type.kind == CaseKind.CONSULTATION):
                errors["case_type"] = (
                    outside_intake.WRONG_KIND if outside else outside_intake.REQUIRED
                )
            elif clinical != (case_type.kind == CaseKind.CLINICAL):
                errors["case_type"] = SPECIMENS_ONLY_CLINICAL if clinical else SPECIMENS_REQUIRED
            elif expected_gynecologic is not None and expected_gynecologic != is_gynecologic:
                errors["case_type"] = GYNECOLOGY_ROUTE_CHANGED
            elif gynecology is not None:
                if is_gynecologic:
                    gynecology = _gynecology_input(gynecology, len(rows))
                else:
                    errors["case_type"] = GYNECOLOGY_ONLY
        if not _held_reference(Priority, [typed["priority_id"]]):
            errors["priority"] = PRIORITY_NOT_OFFERED
        specimen_types = [row.pop("specimen_type_id") for row in rows] if clinical else []
        if clinical:
            active_types = _held_reference(SpecimenType, specimen_types)
        else:
            procedures = _held_reference(Procedure, [row["procedure_id"] for row in rows])
            fixatives = _held_reference(Fixative, [row["fixative_id"] for row in rows])
        intake = None
        if deficiency is not None or oral_requested_at is not None:
            from requisitions.services import prepare_intake

            intake = prepare_intake(
                actor=current,
                deficiency=deficiency,
                oral_requested_at=oral_requested_at,
                part_count=len(rows),
            )
        if outside and not errors:
            outside_intake.check_party(
                current,
                consultation["party"],
                client_id,
                typed["site_id"],
                typed["ordering_clinician_id"],
            )
            outside_intake.hold_material(current, consultation)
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
        if errors:
            raise ValidationError(errors)
        new_parts = []
        for index, row in enumerate(rows):
            part = Part(
                sequence=index + 1, designator=designator_for(index + 1), created_by=current, **row
            )
            if clinical:
                if specimen_types[index] not in active_types:
                    raise PartError(
                        index, ValidationError({"specimen_type": SPECIMEN_TYPE_NOT_OFFERED})
                    )
            elif row["procedure_id"] is not None and row["procedure_id"] not in procedures:
                raise PartError(index, ValidationError({"procedure": PROCEDURE_NOT_OFFERED}))
            elif row["fixative_id"] is not None and row["fixative_id"] not in fixatives:
                raise PartError(index, ValidationError({"fixative": FIXATIVE_NOT_OFFERED}))
            _check_part(index, part, case, outside=outside, clinical=clinical)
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
            # This transaction owns the new row. Its ordinary display facts use today's age.
            chosen = hold_case_patient(
                actor=current, patient_id=recorded.pk, collected_on=case.collected_on
            )
        _copy_patient_facts(case, chosen)
        case.save()
        record_event(actor=current, action="case.accessioned", obj=case, after=_audited(case))
        for index, part in enumerate(new_parts):
            part.case = case
            part.save()
            added = _audited_part(part)
            if clinical:
                ClinicalSpecimen.objects.create(part=part, specimen_type_id=specimen_types[index])
                added["specimen_type"] = specimen_types[index]
            record_event(actor=current, action="part.added", obj=part, after=added)
        if order is not None:
            orders.record(current, case, order)
        if receipt is not None:
            paper_receipts.record(current, case, receipt)
        if outside:
            outside_intake.register(current, case, new_parts, consultation, digest)
        if gynecology is not None:
            from cytology.gynecology import history_for_case, record_history

            methods = gynecology.pop("preparations")
            history = history_for_case(current, case.pk)
            if history is None or not history.evidence:
                raise ValidationError("Gynecologic history is unavailable. Nothing was saved.")
            record_history(
                actor=current,
                case_id=case.pk,
                evidence=history.evidence,
                preparations={
                    part.pk: method for part, method in zip(new_parts, methods, strict=True)
                },
                **gynecology,
            )
        if intake:
            intake(case, new_parts)
        if files:
            _attach_scans(current, case.pk, files)
        stages.start(case.pk, outside=outside)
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
        # A closed case takes no file: the one refusal, before any file is read (the case's
        # attachment policy, cases.apps, asks it again under the same lock).
        refuse_closed(Case.objects.filter(pk=case_id))
        return _attach_scans(current, case_id, files)


def refuse_closed(cases):
    """Refuse the case of `cases` (a queryset of one case, read by its caller under the case's
    lock) when it has reached a closed stage (cases.status.closed()): CLOSED naming the stage, code
    "closed", the stage's code as the error's `stage` parameter. The one refusal of a closed case
    (the module docstring)."""
    from .status import closed, label_of, with_status

    if cases.filter(closed()).exists():
        stage = with_status(cases).values_list("status", flat=True).get()
        raise ValidationError(
            CLOSED.format(status=label_of(stage)), code="closed", params={"stage": stage}
        )


def closed_stage(refusal):
    """The stage a closed-case refusal (refuse_closed) names, or None for any other error."""
    if getattr(refusal, "code", None) != "closed":
        return None
    return (getattr(refusal, "params", None) or {}).get("stage")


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


def lock_case_parts(*, actor, case_id, part_ids=None, open_only=True, clinical=False):
    """Inside a case mutation's transaction, lock its case first, then its parts in letter order.

    The caller holds the actor and any earlier locks described above and checks its own mutation
    role. This helper checks case read scope. If supplied, every requested part must belong to
    this case. A case at a closed stage is refused (refuse_closed: the module docstring) unless
    `open_only` is False, for the one writer that decides the stage itself. A clinical case is
    refused unless `clinical` is True: the change serves clinical cases too. Returns a LockedCase
    and a list of LockedPart in sequence order. Use the part's pk for foreign-key
    writes and case_facts for display. An empty selection locks only the case. Locks last
    through the caller's commit.
    """
    from .selectors import case_records
    from .status import with_status

    if type(open_only) is not bool:
        raise TypeError("open_only is True or False.")

    if not connection.in_atomic_block:
        raise RuntimeError("Lock the case within the transaction that changes it.")
    _read_committed()
    scope = case_records(actor)
    pk = _pk(case_id, Case, "case")
    scoped_case = scope.filter(pk=pk)
    case = (
        scoped_case.select_for_update(of=("self",))
        .values("pk", "revision", "case_type__kind")
        .first()
    )
    if case is None:
        raise ValidationError({"case": "Choose a case you may open."})
    if not clinical and case["case_type__kind"] == CaseKind.CLINICAL:
        raise ValidationError(CLINICAL_CASE, code="clinical")
    # Read again under the lock, in a fresh statement: a case that closed while this waited (a
    # cancellation or a sign-out holds the case row until it commits) is seen, and takes no work.
    if open_only:
        refuse_closed(scoped_case)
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
