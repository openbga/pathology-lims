"""Correcting, moving and cancelling a case, each with a reason, each a record (CaseCorrection)
that keeps what it replaced: who, when, why, the fields it changed and their values before and
after. The case and its parts hold the current values; nothing recorded is rewritten.

- `correct_case`: the case's accessioning details (cases.services.DETAIL_FIELDS: the site, the
  ordering clinician, the submitter's reference, the priority, the collection day and time, the
  receipt, the clinical history and diagnosis, the requisition's codes). Not the client
  organization: it decides who receives the report, and a case accessioned for the wrong one is
  cancelled and accessioned again. A new collection day copies the patient's sex and age on that
  day again, as accessioning does (the database checks it). Accessioning and client services and
  the supervisor (cases.permissions.KEEPER_ROLES).
- `correct_part`: a part's details (cases.services.PART_FIELDS; SPECIMEN_FIELDS on a clinical
  case, whose specimen type is kept in ClinicalSpecimen). Its container label is patient
  information: only a keeper who holds "Can view patient information" sees or changes it, and
  the label it replaced is kept in its own marked column, never in the history's details.
- `move_case`: the patient the case names. The supervisor only (MOVE_ROLES; the Administrator
  role does a supervisor's work). Both patients are locked before the case (FOR UPDATE, by id,
  patients.services.hold_patients_for_move); the move's page claims the case's revision and both
  patients' revisions, and a change saved meanwhile refuses the move. The case copies the new
  patient's sex and age on its collection day. The case's history and both patients' histories
  record the move by the case's number and both patients' numbers, never a name.
- `cancel_case`: the case keeps its number and records and leaves every list of work
  (cases.selectors.readable_cases); it stays cancelled. A keeper.

Before sign-out only: a case that has reached a closed stage (cases.status.closed(): Cancelled,
Signed out) is not corrected, moved or cancelled. Each of the four refuses it under its own case
lock with the one refusal of a closed case (cases.services.refuse_closed: its words, its code and
the stage). A cancelled case's correction pages answer as missing before that (cases.views).

Lock order (cases.services gives the whole order; each step only where the change needs it):

1. the acting account, and the account a correction names as the receiver (hold_actors);
2. for a move, the new patient's sex value FOR SHARE, then both patients FOR UPDATE in id order;
   for a new collection day, the case's patient FOR SHARE (patients.services.hold_case_patient);
3. the organization, then the site and the clinician a correction names (and the clinician's
   links to the organization), FOR SHARE;
4. the reference rows a correction names (priority; a part's procedure and fixative, or its
   specimen type) FOR SHARE;
5. the case FOR UPDATE, then the part a correction names FOR UPDATE (lock_case_parts);
6. the correction record, then the case or part row, then the change events.

What the page showed comes as its evidence (issue: signed, dated, for one form, one record and one
operator), verified before anything else is read. Every decision is then taken from a reading
under these locks, compared with that evidence: the revisions, each value shown, the patient the
case names (and, for a move, the patient chosen), whether the case is cancelled or closed. A save
that changes nothing is refused. Each refuses to run at an isolation stricter than READ COMMITTED.
"""

import datetime
from dataclasses import dataclass

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import ROLES, has_role, require_role
from catalog.models import CaseKind, Fixative, Priority, Procedure, SpecimenType
from catalog.selectors import (
    offered_fixatives,
    offered_priorities,
    offered_procedures,
    offered_specimen_types,
)
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation
from core.audit import record_event
from core.request_logging import current_request_id
from jobs.locks import share_lock
from patients.ages import age_range
from patients.services import (
    MOVE_DEMONSTRATION,
    hold_case_patient,
    hold_patients_for_move,
    record_case_move,
)
from referrals.guards import require_returns

from . import stages
from .models import Case, CaseCorrection, ClinicalSpecimen, CorrectionKind, Laterality, Part
from .permissions import require_accessioner
from .services import (
    CLINICIAN_NOT_OFFERED,
    FIXATIVE_NOT_OFFERED,
    NOT_A_RECORD,
    NOT_AN_INSTANT,
    PRIORITY_NOT_OFFERED,
    PROCEDURE_NOT_OFFERED,
    RECEIVER_NOT_STAFF,
    SITE_NOT_OFFERED,
    SPECIMEN_TYPE_HAS_ORDERS,
    SPECIMEN_TYPE_NOT_OFFERED,
    _check_case,
    _check_part,
    _count,
    _details,
    _instant,
    _pk,
    _read_committed,
    _text,
    lock_case_parts,
    refuse_closed,
)

MOVE_ROLES = ("supervisor",)
REASON_LIMIT = 2000

REASON_REQUIRED = "Give the reason for the correction."
CHANGED_MEANWHILE = (
    "This case changed after you opened this page. Nothing was saved. The page shows the case as "
    "it is now, with the changes you made applied where nobody else changed the same detail; "
    "check it and save again."
)
PART_CHANGED_MEANWHILE = (
    "This part or its case changed after you opened this page. Nothing was saved. The page shows "
    "the part as it is now, with the changes you made applied where nobody else changed the same "
    "detail; check it and save again."
)
PARTS_OUTSIDE_DATES = (
    "Part {letter}'s removal or fixation time does not fit these dates. Correct the part first, or "
    "check the dates."
)
TARGET_GONE = (
    "The patient you chose is no longer active or recorded, so nothing was moved. Find the patient "
    "again; your reason is kept."
)
# A refusal because what the page showed changed since (the views draw the page again from a new
# reading): the code they look for.
CHANGED = "changed"
NOTHING_CHANGED = "Change at least one detail before saving."
LABEL_NEEDS_PERMISSION = "Only staff who can view patient information correct a container label."
PATIENT_MOVED_MEANWHILE = (
    "This case was moved to another patient after you opened this page. Nothing was saved. Review "
    "the case as it is now."
)

# What the history shows of each corrected field, as its label reads.
CASE_LABELS = {
    "site": "Site",
    "ordering_clinician": "Ordering clinician",
    "submitter_reference": "Submitter's reference",
    "priority": "Priority",
    "collected_on": "Collection date",
    "collected_time": "Collection time",
    "received_at": "Received",
    "received_by": "Received by",
    "received_via": "Arrived by",
    "clinical_history": "Clinical history",
    "clinical_diagnosis": "Clinical diagnosis",
    "requisition_codes": "Diagnosis codes on the requisition",
    "sex_label": "Sex at collection",
    "age_range": "Age at collection",
    "patient": "Patient",
}
PART_LABELS = {
    "specimen_type": "Specimen type",
    "container_label": "Container label",
    "site_text": "Site",
    "laterality": "Laterality",
    "procedure": "Procedure",
    "fixative": "Fixative",
    "containers": "Containers",
    "pieces": "Pieces",
    "removed_at": "Removed from the patient",
    "fixed_at": "Placed in fixative",
}
# Model field: the key the correction's details use.
CASE_COLUMNS = {
    "site_id": "site",
    "ordering_clinician_id": "ordering_clinician",
    "submitter_reference": "submitter_reference",
    "priority_id": "priority",
    "collected_on": "collected_on",
    "collected_time": "collected_time",
    "received_at": "received_at",
    "received_by_id": "received_by",
    "received_via": "received_via",
    "clinical_history": "clinical_history",
    "clinical_diagnosis": "clinical_diagnosis",
    "requisition_codes": "requisition_codes",
}


# --- Boundaries ---------------------------------------------------------------------------------


def _reason(reason):
    if reason is not None and not isinstance(reason, str):
        raise ValidationError({"reason": REASON_REQUIRED})
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": REASON_REQUIRED})
    if len(reason) > REASON_LIMIT:
        raise ValidationError({"reason": f"Keep the reason to {REASON_LIMIT} characters or fewer."})
    return reason


def _revision(value, name="revision"):
    if type(value) is not int or value < 1:
        raise _changed(CHANGED_MEANWHILE)
    return value


def _patient_id(value, name):
    """A patient named by its id (a real integer); patients.services checks it names one."""
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


def _shown(value):
    """A value as a correction's details keep it (JSON): dates and times as ISO text."""
    if isinstance(value, datetime.datetime):
        return value.astimezone(datetime.UTC).isoformat()
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    return value


def changed(message=CHANGED_MEANWHILE):
    """A refusal because what the page showed changed since (code CHANGED)."""
    return ValidationError({"__all__": ValidationError(message, code=CHANGED)})


_changed = changed


# --- What a page showed -------------------------------------------------------------------------
#
# Every correction page carries the evidence of what it showed (issue), issued with the page and
# verified by the service it posts to before anything is decided from it (_issued): signed under
# its own salt, so a value signed for anything else never passes; for one form, one case (and
# part), one operator; at most EVIDENCE_MAX_AGE old (a shift: the page may stay open while the
# requisition is checked). Then, under the locks, the service compares it with what it holds: the
# revisions, the patient the case names, each value shown (a keyed digest, so the value itself is
# never in the page twice nor in the address) and, for a move, the patient chosen. A page whose
# evidence fails any of these saves nothing and is drawn again from a new reading.

EVIDENCE_SALT = "cases.correction-shown"
EVIDENCE_MAX_AGE = 12 * 60 * 60  # seconds
FORMS = ("case", "part", "cancel", "move")
# What each form's evidence holds besides the digests of the values it shows.
_CLAIMS = {
    "case": ("revision", "patient"),
    "part": ("revision", "patient", "part", "part_revision"),
    "cancel": ("revision", "patient"),
    "move": ("revision", "patient", "patient_revision", "to", "to_revision"),
}
EVIDENCE_REFUSED = (
    "This page was opened too long ago, or for another person or record, so nothing was saved. "
    "The page shows the case as it is now; check it and save again."
)


def shown_text(value):
    """One comparable text of a value a page shows, whichever way it was read (a record or its id,
    a stored time, a form's cleaned value)."""
    if value is None:
        return ""
    if hasattr(value, "pk"):
        return str(value.pk)
    if isinstance(value, datetime.datetime):
        return value.astimezone(datetime.UTC).isoformat()
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    return str(value).strip()


def value_digest(name, value):
    """The keyed digest of detail `name` showing `value` (shown_text), as the evidence holds it."""
    return salted_hmac(f"{EVIDENCE_SALT}.{name}", shown_text(value), algorithm="sha256").hexdigest()


def label_digest(label):
    """The keyed digest of a container label as the evidence holds it: never the label."""
    return salted_hmac(f"{EVIDENCE_SALT}.label", label or "", algorithm="sha256").hexdigest()


def issue(
    *,
    actor,
    form,
    case_id,
    revision,
    patient,
    part_id=None,
    part_revision=None,
    values=None,
    label=None,
    patient_revision=None,
    to=None,
    to_revision=None,
):
    """The evidence of what a correction page shows `actor`: an opaque value, signed
    (django.core.signing, EVIDENCE_SALT) and dated, for `form` ("case", "part", "cancel" or "move")
    of case `case_id`, carrying the case's `revision` and the patient it names (`patient`, an id);
    for a part form, the part (`part_id`, at `part_revision`); for a form of details, a keyed
    digest of each value shown (`values`: name to value, as read) and of the stored container label
    a holder's part form shows (`label`); for a move, the revision of the case's patient
    (`patient_revision`) and the patient chosen (`to`, at `to_revision`). Built from the page's own
    reading, never read again here. Only the services (and the pages drawing themselves again) read
    it back, verified (read_evidence)."""
    if form not in FORMS:
        raise ValueError(f"No correction form {form!r}.")
    claim = {"form": form, "case": case_id, "operator": actor.pk}
    given = {
        "revision": revision,
        "patient": patient,
        "part": part_id,
        "part_revision": part_revision,
        "patient_revision": patient_revision,
        "to": to,
        "to_revision": to_revision,
    }
    claim.update({name: given[name] for name in _CLAIMS[form]})
    for name, value in (values or {}).items():
        claim[name] = value_digest(name, value)
    if label is not None:
        claim["container_label"] = label_digest(label)
    return signing.dumps(claim, salt=EVIDENCE_SALT, compress=True)


def read_evidence(shown, *, form, actor, case_id, part_id=None):
    """The evidence in `shown` (issue), verified: signed by this application for a correction page,
    at most EVIDENCE_MAX_AGE old, for `form`, for case `case_id` (and part `part_id`) and for
    `actor`, each claim it must hold a whole number. The claim (a dict), or None."""
    if not isinstance(shown, str) or not shown:
        return None
    try:
        claim = signing.loads(shown, salt=EVIDENCE_SALT, max_age=EVIDENCE_MAX_AGE)
    except signing.BadSignature:  # altered, signed for something else, or too old
        return None
    if (
        not isinstance(claim, dict)
        or claim.get("form") != form
        or form not in FORMS
        or claim.get("case") != case_id
        or claim.get("operator") != getattr(actor, "pk", None)
    ):
        return None
    for name in _CLAIMS[form]:
        if type(claim.get(name)) is not int:
            return None
    if form == "part" and claim["part"] != part_id:
        return None
    return claim


def _issued(shown, *, form, actor, case_id, part_id=None):
    """The evidence a service was given, verified before anything is decided from it
    (read_evidence); anything else is refused as changed (EVIDENCE_REFUSED)."""
    claim = read_evidence(shown, form=form, actor=actor, case_id=case_id, part_id=part_id)
    if claim is None:
        raise changed(EVIDENCE_REFUSED)
    return claim


# --- What a form shows of the records it refers to (review CC-23) -------------------------------
#
# A choice reads as its record's label, as the form's field draws it (a site with its
# organization, a clinician by family name, an account by its name): renaming a record changes
# what the page showed without changing the case or the part. The evidence holds a keyed digest of
# each choice as drawn (`<field>_row`: the id and the label), of every option a list draws whole
# (`<field>_options`) and, for a move, of each patient's sex as the comparison shows it. The
# services compare them under their locks; a difference is refused (RELABELLED) and the page drawn
# again as it reads now.

RELABELLED = (
    "A choice on this page reads differently now: it was renamed, retired or restored after you "
    "opened the page. Nothing was saved. The page shows it as it reads now; check it and save "
    "again."
)


def choice_text(field, record):
    """A choice as form field `field` draws it: the record's id and the field's label for it."""
    return "" if record is None else f"{record.pk}#{field.label_from_instance(record)}"


def options_text(field, records):
    """The options form field `field` draws, each as choice_text, in id order."""
    return ";".join(choice_text(field, record) for record in sorted(records, key=lambda r: r.pk))


def case_choices(*, site_id, ordering_clinician_id, priority_id, received_by_id):
    """What a case's correction form shows of the records it refers to, as the evidence keeps it:
    the site, the ordering clinician, the priority and the receiver chosen now, and the priorities
    the form offers (the sites, clinicians and accounts are looked up as one types: only the one
    chosen is drawn)."""
    from .forms import CaseCorrectionForm

    fields = CaseCorrectionForm.base_fields
    priorities = list(offered_priorities(priority_id))
    chosen = {
        "site": ClientSite.objects.select_related("client").filter(pk=site_id).first(),
        "ordering_clinician": Clinician.objects.filter(pk=ordering_clinician_id).first(),
        "priority": next((p for p in priorities if p.pk == priority_id), None),
        "received_by": User.objects.filter(pk=received_by_id).first(),
    }
    shown = {f"{name}_row": choice_text(fields[name], record) for name, record in chosen.items()}
    shown["priority_options"] = options_text(fields["priority"], priorities)
    return shown


def part_choices(*, procedure_id, fixative_id):
    """(What a part's correction form shows of the records it refers to, as the evidence keeps it:
    the procedure and the fixative chosen now and every one the form offers; the offered records,
    by field, for the form to draw from this one reading)."""
    from .forms import PartCorrectionForm

    return _offered_choices(
        PartCorrectionForm.base_fields,
        {
            "procedure": (list(offered_procedures(procedure_id)), procedure_id),
            "fixative": (list(offered_fixatives(fixative_id)), fixative_id),
        },
    )


def specimen_choices(*, specimen_type_id):
    """part_choices for a clinical part, whose form chooses its specimen type."""
    from .forms import SpecimenCorrectionForm

    return _offered_choices(
        SpecimenCorrectionForm.base_fields,
        {
            "specimen_type": (
                list(offered_specimen_types(specimen_type_id)),
                specimen_type_id,
            ),
        },
    )


def _offered_choices(fields, offered):
    shown = {}
    for name, (records, current) in offered.items():
        chosen = next((record for record in records if record.pk == current), None)
        shown[f"{name}_row"] = choice_text(fields[name], chosen)
        shown[f"{name}_options"] = options_text(fields[name], records)
    return shown, {name: records for name, (records, _current) in offered.items()}


def move_choices(*, patient_sex, to_sex):
    """What a move's comparison shows of the records it refers to: each patient's sex, as read."""
    return {"patient_sex": patient_sex, "to_sex": to_sex}


def _shows(claim, values):
    """Whether the evidence's digests are those of `values` (name to value), every one of them."""
    return all(claim.get(name) == value_digest(name, value) for name, value in values.items())


shows = _shows


def _person(user_id):
    row = User.objects.filter(pk=user_id).values("first_name", "last_name", "username").first()
    if row is None:
        return ""
    return (
        " ".join(part for part in (row["first_name"], row["last_name"]) if part) or row["username"]
    )


def _held_case(actor, case_id):
    """The case FOR UPDATE, read under the lock (step 5): one the account may open, refused when
    it has reached a closed stage (cancelled, signed out) by the one refusal of a closed case,
    cases.services.refuse_closed, read again under this lock. Returns the Case."""
    from .selectors import case_records

    case = (
        Case.objects.select_for_update(of=("self",))
        .filter(pk__in=case_records(actor).filter(pk=case_id))
        # The clinical age is patient information: read only by a change that needs it (a new
        # collection day, a move keep the one they replace).
        .defer("age_value", "age_unit")
        .first()
    )
    if case is None:
        raise ValidationError({"case": NOT_A_RECORD})
    refuse_closed(Case.objects.filter(pk=case.pk))
    return case


# What other apps end on a case move, a cancellation or a closed case linked by a merge.
# Each hook runs with the acting account, the case id and whether the case was linked by a
# merge without being moved. It runs in the change's transaction, after the
# patients' and the case's locks. It takes the locks of what it ends and returns the function that
# ends it at the change's one time (finish(at)), or None: the time is read once, after every lock
# (_case_leaving, then _next_in_history), so the change, its correction and what it ends carry the
# same time, after the work those locks waited for (emergency access ends its uses in force on the
# case: emergency.apps). Registered once, from an AppConfig.ready().
CASE_LEFT_HOOKS = []


def when_case_left(hook):
    """Register `hook` for a case move, cancellation or closed case linked by a merge."""
    if hook not in CASE_LEFT_HOOKS:
        CASE_LEFT_HOOKS.append(hook)
    return hook


def _case_leaving(actor, case_id, *, linked_by_merge=False):
    """Each hook's locks, in registration order; the ends they record at the change's time."""
    finishing = []
    for hook in CASE_LEFT_HOOKS:
        finish = hook(actor=actor, case_id=case_id, linked_by_merge=linked_by_merge)
        if finish is not None:
            finishing.append(finish)
    return finishing


def _next_in_history(case_id):
    """(when, the number) of the next change in case `case_id`'s history, read once, after the
    case's lock (every change of a case takes it first, so the order is the lock's) and after
    every other lock the change takes (_case_leaving): the database's clock, never before the
    case's last recorded event (its accession included) or correction, and never ahead of the
    database's clock either, which a record a change causes may not be dated beyond (an emergency
    access end: emergency migration 0002); and the number after its last correction's. A change
    waiting for the lock is thus never dated or shown before the change it followed. An event
    written by an older application whose clock ran ahead may still sort after the change."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT LEAST(
                GREATEST(
                    statement_timestamp(),
                    (SELECT max(e.occurred_at) FROM core_auditevent e
                     WHERE e.object_type = 'cases.case' AND e.object_id = %s),
                    (SELECT max(c.recorded_at) FROM cases_casecorrection c WHERE c.case_id = %s)
                ),
                clock_timestamp()
            ),
            COALESCE(
                (SELECT max(c.sequence) FROM cases_casecorrection c WHERE c.case_id = %s), 0
            ) + 1
            """,
            [str(case_id), case_id, case_id],
        )
        return cursor.fetchone()


def _returned(correction):
    """The correction a service hands back: read again without its marked columns (the label and
    clinical age it replaced), so a caller never holds one it was not given."""
    return CaseCorrection.objects.defer(
        "previous_container_label", "previous_age_value", "previous_age_unit"
    ).get(pk=correction.pk)


def _record(*, actor, case, kind, fields, before, after, reason, part=None, timing=None, **extra):
    """The correction's record, under the case's lock: dated and numbered by _next_in_history (or
    `timing`, the (time, number) the change read once already)."""
    recorded_at, sequence = timing or _next_in_history(case.pk)
    return CaseCorrection.objects.create(
        case=case,
        part=part,
        kind=kind,
        fields=list(fields),
        before=before,
        after=after,
        reason=reason,
        recorded_by=actor,
        recorded_at=recorded_at,
        sequence=sequence,
        request_ref=current_request_id(),
        **extra,
    )


# --- Case details -------------------------------------------------------------------------------


def _case_values(case):
    """The correctable details of `case` as the correction's details keep them: records by id
    with the label they read then (a clinician by id only: a clinician's name stays out of
    history details), others as given."""
    values = {}
    for column, key in CASE_COLUMNS.items():
        values[key] = _shown(getattr(case, column))
    return values


def _labels(values):
    """Labels for the records a correction names, as they read now: the site's and the
    priority's names, the receiver's name. Never a clinician's name (rule 3)."""
    labels = {}
    if values.get("site"):
        labels["site_name"] = (
            ClientSite.objects.filter(pk=values["site"]).values_list("name", flat=True).first()
        )
    if values.get("priority"):
        labels["priority_name"] = (
            Priority.objects.filter(pk=values["priority"]).values_list("name", flat=True).first()
        )
    if values.get("received_by"):
        labels["received_by_name"] = _person(values["received_by"])
    return labels


@sensitive_variables()
@transaction.atomic
def correct_case(*, actor, case_id, shown, reason, **details):
    """Correct the accessioning details of case `case_id` (every one of DETAIL_FIELDS given, as
    the correction form gives them). `shown`: the evidence the form was issued with (issue, form
    "case"): verified first, then compared under the case's lock with the case's revision, the
    patient it names and each detail it holds; a difference is refused (code CHANGED). Returns the
    CaseCorrection."""
    require_accessioner(actor)  # who asks, before anything is read or locked
    _read_committed()
    case_id = _pk(case_id, Case, "case")
    claim = _issued(shown, form="case", actor=actor, case_id=case_id)
    reason = _reason(reason)
    typed = _details(details)
    if typed["received_at"] is None:  # the case was received: a correction keeps a receipt time
        raise ValidationError({"received_at": NOT_AN_INSTANT})
    from .selectors import case_records

    stored = (
        case_records(actor)
        .filter(pk=case_id)
        .values(
            "client_id",
            "patient_id",
            "collected_on",
            "site_id",
            "ordering_clinician_id",
            "priority_id",
            "case_type__kind",
            outside=Q(consultation__isnull=False),
        )
        .first()
    )
    if stored is None:
        raise ValidationError({"case": NOT_A_RECORD})
    receiver_id = typed["received_by_id"]
    if receiver_id is None:
        raise ValidationError({"received_by": RECEIVER_NOT_STAFF})
    accounts = {actor.pk: actor}
    if receiver_id not in accounts:
        receiver = User.objects.filter(pk=receiver_id).first()
        if receiver is None:
            raise ValidationError({"received_by": RECEIVER_NOT_STAFF})
        accounts[receiver_id] = receiver
    # 1. The acting account and the receiver it names.
    readings = {reading.pk: reading for reading in hold_actors(list(accounts.values()))}
    current = readings.get(actor.pk)
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_accessioner(current)
    with scope(list(readings.values())):
        return _correct_case(current, readings, case_id, stored, claim, reason, typed)


def _correct_case(current, readings, case_id, stored, claim, reason, typed):
    errors = {}
    # Whether the day changes, from the reading of the case's columns that names no patient
    # information (the case is read again under its lock, step 5).
    day_changes = stored["collected_on"] != typed["collected_on"]
    # 2. A new collection day: the patient FOR SHARE, and its sex and age on that day.
    facts = None
    if day_changes:
        facts = hold_case_patient(
            actor=current, patient_id=stored["patient_id"], collected_on=typed["collected_on"]
        )
    # 3. The organization, the site and the clinician the correction names, and those the case
    # names now (the page showed them).
    share_lock(Client, [stored["client_id"]])
    share_lock(ClientSite, [typed["site_id"], stored["site_id"]])
    share_lock(Clinician, [typed["ordering_clinician_id"], stored["ordering_clinician_id"]])
    if typed["ordering_clinician_id"] is not None:
        links = list(
            ClinicianAffiliation.objects.filter(
                clinician_id=typed["ordering_clinician_id"], client_id=stored["client_id"]
            ).values_list("pk", flat=True)
        )
        share_lock(ClinicianAffiliation, links)
    # 4. The priority chosen and the one the case names now.
    share_lock(Priority, [typed["priority_id"], stored["priority_id"]])
    # 5. The case, read under its lock.
    case = _held_case(current, case_id)
    if case.patient_id != claim["patient"] or case.patient_id != stored["patient_id"]:
        raise _changed(PATIENT_MOVED_MEANWHILE)
    if (
        case.revision != claim["revision"]
        or case.client_id != stored["client_id"]
        or case.collected_on != stored["collected_on"]
        or not _shows(claim, _case_values(case))
    ):
        raise _changed(CHANGED_MEANWHILE)
    shown_choices = case_choices(
        site_id=case.site_id,
        ordering_clinician_id=case.ordering_clinician_id,
        priority_id=case.priority_id,
        received_by_id=case.received_by_id,
    )
    if not _shows(claim, shown_choices):
        raise _changed(RELABELLED)
    before = _case_values(case)
    previous_age = (case.age_value, case.age_unit) if day_changes else (None, "")
    previous_copy = (case.sex_label, age_range(case.age_range_upper_years, case.age_estimated))
    stored_receipt = case.received_at
    for column in CASE_COLUMNS:
        setattr(case, column, typed[column])
    after = _case_values(case)
    changed = [key for key in after if after[key] != before[key]]
    if not changed:
        raise ValidationError({"__all__": NOTHING_CHANGED})
    if stored["outside"]:
        if {"site", "ordering_clinician", "submitter_reference"}.intersection(changed):
            raise ValidationError("Correct the referring details on the consultation record.")
        if {"received_at", "received_by"}.intersection(changed):
            raise ValidationError("A consultation keeps its original receipt time and receiver.")
    # What a correction newly chooses must be offered now; what it keeps may have been retired.
    if "site" in changed and typed["site_id"] is not None:
        site = ClientSite.objects.filter(pk=typed["site_id"]).values("client_id", "is_active")
        site = site.first()
        if site is None or site["client_id"] != case.client_id or not site["is_active"]:
            errors["site"] = SITE_NOT_OFFERED
    if "ordering_clinician" in changed and typed["ordering_clinician_id"] is not None:
        active = Clinician.objects.filter(pk=typed["ordering_clinician_id"], is_active=True)
        linked = ClinicianAffiliation.objects.filter(
            clinician_id=typed["ordering_clinician_id"],
            client_id=case.client_id,
            is_active=True,
        )
        if not (active.exists() and linked.exists()):
            errors["ordering_clinician"] = CLINICIAN_NOT_OFFERED
    if (
        "priority" in changed
        and not Priority.objects.filter(pk=typed["priority_id"], is_active=True).exists()
    ):
        errors["priority"] = PRIORITY_NOT_OFFERED
    if "received_by" in changed:
        receiver = readings.get(typed["received_by_id"])
        if receiver is None or receiver.client_id is not None or not has_role(receiver, *ROLES):
            errors["received_by"] = RECEIVER_NOT_STAFF
    _check_case(case, errors)
    # The case's existing parts against the corrected dates, read under the case's lock (a part
    # changes only under it): a collection day or a receipt a part's removal or fixation no longer
    # fits is refused, as accessioning and a part's correction would refuse it.
    if {"collected_on", "received_at"}.intersection(changed) and not errors:
        for part in (
            Part.objects.filter(case_id=case.pk).defer("container_label").order_by("sequence")
        ):
            try:
                _check_part(
                    0,
                    part,
                    case,
                    skip=("container_label",),
                    outside=stored["outside"],
                    clinical=stored["case_type__kind"] == CaseKind.CLINICAL,
                )
            except ValidationError:
                field = _date_a_part_refuses(part, case, changed, stored_receipt)
                errors[field] = PARTS_OUTSIDE_DATES.format(letter=part.designator)
                break
    if errors:
        raise ValidationError(errors)
    fields = list(changed)
    extra = {}
    if day_changes:
        # The case copies its patient's sex and age on the new day (the database checks it and
        # fills the clinical age); the clinical age it replaced is kept, marked.
        case.sex_at_collection_id = facts.sex_id
        case.sex_label = facts.sex
        case.age_range_upper_years = facts.age_range_upper_years
        case.age_estimated = facts.age_estimated
        case.age_value = None
        case.age_unit = ""
        now_copy = (facts.sex, age_range(facts.age_range_upper_years, facts.age_estimated))
        before.update(sex_label=previous_copy[0], age_range=previous_copy[1])
        after.update(sex_label=now_copy[0], age_range=now_copy[1])
        fields += ["sex_label", "age_range"]
        extra = {"previous_age_value": previous_age[0], "previous_age_unit": previous_age[1]}
    return _save_details(current, case, before, after, fields, reason, **extra)


def _save_details(current, case, before, after, fields, reason, **extra):
    """Record the validated change under the case lock. Consultation order
    corrections use this same history and add the source revision before commit."""
    expected_revision = case.revision
    kept = set(fields)
    before_shown = {key: before[key] for key in before if key in kept}
    after_shown = {key: after[key] for key in after if key in kept}
    before_shown.update(_labels(before_shown))
    after_shown.update(_labels(after_shown))
    # 6. The record first: the database lets the collection day change only with it.
    correction = _record(
        actor=current,
        case=case,
        kind=CorrectionKind.DETAILS,
        fields=fields,
        before=before_shown,
        after=after_shown,
        reason=reason,
        **extra,
    )
    case.revision += 1
    columns = [column for column, key in CASE_COLUMNS.items() if key in kept]
    if "collected_on" in kept:
        columns += [
            "sex_at_collection_id",
            "sex_label",
            "age_range_upper_years",
            "age_estimated",
            "age_value",
            "age_unit",
        ]
    case.save(update_fields=[*columns, "revision"])
    record_event(
        actor=current,
        action="case.corrected",
        obj=case,
        before={**before_shown, "revision": expected_revision},
        after={**after_shown, "revision": case.revision, "correction": correction.pk},
        reason=reason,
    )
    return _returned(correction)


def _date_a_part_refuses(part, case, changed, stored_receipt):
    """The corrected date that `part` no longer fits, for the field its error goes under: the
    collection day when the part is refused against it with the receipt as it was, else the
    receipt (each of the part's date rules names one of the two)."""
    if "received_at" not in changed:
        return "collected_on"
    if "collected_on" not in changed:
        return "received_at"
    typed_receipt = case.received_at
    case.received_at = stored_receipt
    try:
        _check_part(0, part, case, skip=("container_label",))
    except ValidationError:
        return "collected_on"
    finally:
        case.received_at = typed_receipt
    return "received_at"


# --- A part's details ---------------------------------------------------------------------------


def _part_details(details, *, outside=False, clinical=False):
    """The part details given, typed; absent ones are left as they are (a keeper without the
    patient-information permission gives no container label)."""
    from .services import PART_FIELDS, SPECIMEN_FIELDS

    if unknown := set(details) - set(SPECIMEN_FIELDS if clinical else PART_FIELDS):
        raise ValidationError(f"Unknown part details: {', '.join(sorted(unknown))}.")
    typed = {}
    if "specimen_type" in details:
        typed["specimen_type_id"] = _pk(details["specimen_type"], SpecimenType, "specimen_type")
    for name in ("container_label", "site_text", "laterality"):
        if name in details:
            typed[name] = _text(name, details[name])
    if "procedure" in details:
        typed["procedure_id"] = _pk(details["procedure"], Procedure, "procedure", optional=outside)
    if "fixative" in details:
        typed["fixative_id"] = _pk(details["fixative"], Fixative, "fixative", optional=outside)
    if "containers" in details:
        typed["containers"] = _count("containers", details["containers"], optional=outside)
    if "pieces" in details:
        typed["pieces"] = _count("pieces", details["pieces"], optional=True)
    for name in ("removed_at", "fixed_at"):
        if name in details:
            typed[name] = _instant(name, details[name], optional=True)
    return typed


def _part_values(part):
    if specimen := getattr(part, "specimen", None):
        return {
            "specimen_type": specimen.specimen_type_id,
            "site_text": part.site_text,
            "containers": part.containers,
        }
    return {
        "site_text": part.site_text,
        "laterality": part.laterality,
        "procedure": part.procedure_id,
        "fixative": part.fixative_id,
        "containers": part.containers,
        "pieces": part.pieces,
        "removed_at": _shown(part.removed_at),
        "fixed_at": _shown(part.fixed_at),
    }


def _part_labels(values):
    labels = {}
    if values.get("specimen_type"):
        labels["specimen_type_name"] = (
            SpecimenType.objects.filter(pk=values["specimen_type"])
            .values_list("name", flat=True)
            .first()
        )
    if values.get("procedure"):
        labels["procedure_name"] = (
            Procedure.objects.filter(pk=values["procedure"]).values_list("name", flat=True).first()
        )
    if values.get("fixative"):
        labels["fixative_name"] = (
            Fixative.objects.filter(pk=values["fixative"]).values_list("name", flat=True).first()
        )
    if values.get("laterality"):
        labels["laterality_name"] = Laterality(values["laterality"]).label
    return labels


@sensitive_variables()
@transaction.atomic
@stages.follow
def correct_part(*, actor, case_id, part_id, shown, reason, **details):
    """Correct the details of part `part_id` of case `case_id` (PART_FIELDS, or SPECIMEN_FIELDS of
    a clinical case; those not given stay as they are). `shown`: the evidence the form was issued
    with (issue, form "part"): verified first, then compared under the case's and the part's locks
    with the case's revision and the patient it names, the part's revision and each detail it holds
    (the container label, when the change gives one); a difference is refused (code CHANGED), so a
    part form opened before the case moved saves nothing. A container label is given only by a
    keeper who holds "Can view patient information". Returns the CaseCorrection."""
    from consultations.intake import check_group
    from consultations.selectors import is_consultation
    from core.patient_information import may_view

    require_accessioner(actor)
    _read_committed()
    case_id = _pk(case_id, Case, "case")
    part_id = _pk(part_id, Part, "part")
    claim = _issued(shown, form="part", actor=actor, case_id=case_id, part_id=part_id)
    reason = _reason(reason)
    # 1. The acting account.
    readings = hold_actors([actor])
    current = readings[0] if readings else None
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_accessioner(current)
    outside = is_consultation(current, case_id)
    # The records the part names now (the page showed them; read again under the part's lock).
    named = (
        Part.objects.filter(pk=part_id, case_id=case_id)
        .values("procedure_id", "fixative_id", "clinical_specimen__specimen_type_id")
        .first()
    ) or {}
    clinical = named.get("clinical_specimen__specimen_type_id") is not None
    typed = _part_details(details, outside=outside, clinical=clinical)
    if "container_label" in typed and not may_view(current):
        raise PermissionDenied(LABEL_NEEDS_PERMISSION)
    with scope(readings):
        # 4. The procedure, fixative and specimen type the correction names, and those named now.
        share_lock(Procedure, [typed.get("procedure_id"), named.get("procedure_id")])
        share_lock(Fixative, [typed.get("fixative_id"), named.get("fixative_id")])
        if clinical:
            share_lock(
                SpecimenType,
                [typed.get("specimen_type_id"), named["clinical_specimen__specimen_type_id"]],
            )
        # 5. The case, then the part, each still what the form showed.
        held = _held_case(current, case_id)
        if held.patient_id != claim["patient"]:
            raise _changed(PATIENT_MOVED_MEANWHILE)
        if held.revision != claim["revision"]:
            raise _changed(PART_CHANGED_MEANWHILE)
        _locked, locked_parts = lock_case_parts(
            actor=current, case_id=case_id, part_ids=[part_id], clinical=True
        )
        if not locked_parts:
            raise ValidationError({"part": NOT_A_RECORD})
        # The container label is patient information: read only when the change gives one, and
        # then compared with the label the page showed (a page that showed none gives none).
        labelled = "container_label" in typed
        parts = Part.objects.all() if labelled else Part.objects.defer("container_label")
        part = parts.get(pk=part_id)
        specimen = part.specimen = ClinicalSpecimen.objects.get(pk=part_id) if clinical else None
        if (
            part.revision != claim["part_revision"]
            or not _shows(claim, _part_values(part))
            or (labelled and claim.get("container_label") != label_digest(part.container_label))
        ):
            raise _changed(PART_CHANGED_MEANWHILE)
        shown_choices, _offered = (
            specimen_choices(specimen_type_id=specimen.specimen_type_id)
            if clinical
            else part_choices(procedure_id=part.procedure_id, fixative_id=part.fixative_id)
        )
        if not _shows(claim, shown_choices):
            raise _changed(RELABELLED)
        expected_revision = part.revision
        case = held
        before = _part_values(part)
        previous_label = part.container_label if labelled else ""
        for name, value in typed.items():
            setattr(specimen if name == "specimen_type_id" else part, name, value)
        after = _part_values(part)
        changed = [key for key in after if after[key] != before[key]]
        label_changed = "container_label" in typed and part.container_label != previous_label
        if outside and ("containers" in changed or label_changed):
            raise ValidationError("Keep the original items. Correct markings on their receipts.")
        if not changed and not label_changed:
            raise ValidationError({"__all__": NOTHING_CHANGED})
        if (
            "procedure" in changed
            and part.procedure_id is not None
            and not Procedure.objects.filter(pk=part.procedure_id, is_active=True).exists()
        ):
            raise ValidationError({"procedure": PROCEDURE_NOT_OFFERED})
        if (
            "fixative" in changed
            and part.fixative_id is not None
            and not Fixative.objects.filter(pk=part.fixative_id, is_active=True).exists()
        ):
            raise ValidationError({"fixative": FIXATIVE_NOT_OFFERED})
        if (
            "specimen_type" in changed
            and not SpecimenType.objects.filter(
                pk=specimen.specimen_type_id, is_active=True
            ).exists()
        ):
            raise ValidationError({"specimen_type": SPECIMEN_TYPE_NOT_OFFERED})
        if "specimen_type" in changed:
            from clinical.selectors import not_performed_on

            if tests := not_performed_on(part.pk, specimen.specimen_type_id):
                raise ValidationError(
                    {
                        "specimen_type": SPECIMEN_TYPE_HAS_ORDERS.format(
                            type=specimen.specimen_type.name, tests=", ".join(tests)
                        )
                    }
                )
        try:
            if outside:
                check_group(after, 0)
            _check_part(
                0,
                part,
                case,
                skip=() if labelled else ("container_label",),
                outside=outside,
                clinical=clinical,
            )
        except ValidationError as exc:
            raise ValidationError(exc.error_dict if hasattr(exc, "error_dict") else exc) from None
        before_shown = {key: before[key] for key in changed}
        after_shown = {key: after[key] for key in changed}
        before_shown.update(_part_labels(before_shown))
        after_shown.update(_part_labels(after_shown))
        fields = list(changed) + (["container_label"] if label_changed else [])
        correction = _record(
            actor=current,
            case=case,
            part=part,
            kind=CorrectionKind.PART,
            fields=fields,
            before=before_shown,
            after=after_shown,
            reason=reason,
            previous_container_label=previous_label if label_changed else "",
        )
        part.revision += 1
        columns = [
            {"procedure": "procedure_id", "fixative": "fixative_id"}.get(key, key)
            for key in changed
            if key != "specimen_type"
        ]
        if "specimen_type" in changed:
            specimen.save(update_fields=["specimen_type"])
        if label_changed:
            columns.append("container_label")
        part.save(update_fields=[*columns, "revision"])
        # The part's change event: a changed container label is said to have changed, never what
        # it held (core.audit withholds the marked field).
        record_event(
            actor=current,
            action="part.corrected",
            obj=part,
            before={
                **before_shown,
                **({"container_label": previous_label} if label_changed else {}),
                "revision": expected_revision,
            },
            after={
                **after_shown,
                **({"container_label": part.container_label} if label_changed else {}),
                "revision": part.revision,
                "correction": correction.pk,
            },
            reason=reason,
        )
        return _returned(correction)


# --- Cancelling ---------------------------------------------------------------------------------


@sensitive_variables()
@transaction.atomic
def cancel_case(*, actor, case_id, shown, reason):
    """Cancel case `case_id`, with a reason: it keeps its number and records, leaves every list of
    work and stays cancelled. `shown`: the evidence the page was issued with (issue, form
    "cancel"): verified first, then compared under the case's lock with the case's revision and
    the patient it names; a difference is refused (code CHANGED). Returns the CaseCorrection."""
    require_accessioner(actor)
    _read_committed()
    case_id = _pk(case_id, Case, "case")
    claim = _issued(shown, form="cancel", actor=actor, case_id=case_id)
    reason = _reason(reason)
    readings = hold_actors([actor])
    current = readings[0] if readings else None
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_accessioner(current)
    with scope(readings):
        case = _held_case(current, case_id)
        if case.patient_id != claim["patient"]:
            raise _changed(PATIENT_MOVED_MEANWHILE)
        if case.revision != claim["revision"]:
            raise _changed(CHANGED_MEANWHILE)
        require_returns(case.pk)
        expected_revision = case.revision
        # What leaves with the case is locked now; then the one time of the cancellation, its
        # correction and the ends it causes, read after every lock (an end never before it).
        finishing = _case_leaving(current, case.pk)
        timing = _next_in_history(case.pk)
        correction = _record(
            actor=current,
            case=case,
            kind=CorrectionKind.CANCEL,
            fields=["cancelled_at"],
            before={"status": "open"},
            after={"status": "cancelled"},
            reason=reason,
            timing=timing,
        )
        case.cancelled_at = timing[0]
        case.revision += 1
        case.save(update_fields=["cancelled_at", "revision"])
        record_event(
            actor=current,
            action="case.cancelled",
            obj=case,
            before={"revision": expected_revision},
            after={
                "cancelled_at": case.cancelled_at.isoformat(),
                "revision": case.revision,
                "correction": correction.pk,
            },
            reason=reason,
        )
        for finish in finishing:
            finish(timing[0])
        return _returned(correction)


# --- Moving to another patient ------------------------------------------------------------------


def may_move(user):
    return has_role(user, *MOVE_ROLES)


@sensitive_variables()
@transaction.atomic
def move_case(*, actor, case_id, shown, reason):
    """Move case `case_id` to the patient its comparison showed, with a reason. `shown`: the
    evidence the comparison was issued with (issue, form "move"): the case's revision, the patient
    it named and that patient's revision, and the patient chosen at its revision; verified first,
    then compared under the patients' and the case's locks: a change saved meanwhile refuses the
    move (code CHANGED). Returns the CaseCorrection."""
    require_role(actor, *MOVE_ROLES)
    _read_committed()
    case_id = _pk(case_id, Case, "case")
    claim = _issued(shown, form="move", actor=actor, case_id=case_id)
    from_id = _patient_id(claim["patient"], "patient")
    to_id = _patient_id(claim["to"], "to_patient")
    expected_revision = _revision(claim["revision"])
    from_revision, to_revision = claim["patient_revision"], claim["to_revision"]
    reason = _reason(reason)
    from .selectors import case_records

    stored = (
        case_records(actor)
        .filter(pk=case_id)
        .values("patient_id", "collected_on", "is_demonstration")
        .first()
    )
    if stored is None:
        raise ValidationError({"case": NOT_A_RECORD})
    if stored["patient_id"] != from_id:
        raise _changed(PATIENT_MOVED_MEANWHILE)
    # 1. The acting account.
    readings = hold_actors([actor])
    current = readings[0] if readings else None
    if current is None:
        raise PermissionDenied("Your role does not permit this action.")
    require_role(current, *MOVE_ROLES)
    with scope(readings):
        # 2. The new patient's sex value, then both patients FOR UPDATE, by id.
        left, joined = hold_patients_for_move(
            actor=current,
            left_id=from_id,
            joined_id=to_id,
            collected_on=stored["collected_on"],
            left_revision=from_revision,
            joined_revision=to_revision,
            demonstration=stored["is_demonstration"],
        )
        # 5. The case, read under its lock: still the patient the page showed, at its revision.
        case = _held_case(current, case_id)
        if case.patient_id != from_id:
            raise _changed(PATIENT_MOVED_MEANWHILE)
        if case.revision != expected_revision:
            raise _changed(CHANGED_MEANWHILE)
        if case.collected_on != stored["collected_on"]:
            raise _changed(CHANGED_MEANWHILE)
        # Each patient's sex as the comparison showed it (the new patient's sex value is held).
        if not _shows(claim, move_choices(patient_sex=left.sex, to_sex=joined.sex)):
            raise _changed(RELABELLED)
        correction = _apply_move(
            current, case, left_id=left.pk, left_number=left.number, joined=joined, reason=reason
        )
        record_case_move(
            actor=current,
            case_number=case.number,
            case_demonstration=case.is_demonstration,
            left=left,
            joined=joined,
            reason=reason,
        )
        return _returned(correction)


@sensitive_variables()
def _apply_move(current, case, *, left_id, left_number, joined, reason, merge=None):
    """An open case, locked and checked against the comparison by the caller."""
    expected_revision = case.revision
    previous_age = (case.age_value, case.age_unit)
    before = {
        "patient": left_number,
        "sex_label": case.sex_label,
        "age_range": age_range(case.age_range_upper_years, case.age_estimated),
    }
    after = {
        "patient": joined.number,
        "sex_label": joined.sex,
        "age_range": age_range(joined.age_range_upper_years, joined.age_estimated),
    }
    # What leaves with the case is locked now; then the move's one time (_case_leaving).
    finishing = _case_leaving(current, case.pk)
    timing = _next_in_history(case.pk)
    # 6. The record first: the database lets the patient change only with it.
    correction = _record(
        actor=current,
        case=case,
        kind=CorrectionKind.MOVE,
        fields=["patient", "sex_label", "age_range"],
        before=before,
        after=after,
        reason=reason,
        from_patient_id=left_id,
        to_patient_id=joined.pk,
        previous_age_value=previous_age[0],
        previous_age_unit=previous_age[1],
        timing=timing,
        merge=merge,
    )
    case.patient_id = joined.pk
    case.sex_at_collection_id = joined.sex_id
    case.sex_label = joined.sex
    case.age_range_upper_years = joined.age_range_upper_years
    case.age_estimated = joined.age_estimated
    case.age_value = None  # the database copies the clinical age on the collection day
    case.age_unit = ""
    case.revision += 1
    case.save(
        update_fields=[
            "patient_id",
            "sex_at_collection_id",
            "sex_label",
            "age_range_upper_years",
            "age_estimated",
            "age_value",
            "age_unit",
            "revision",
        ]
    )
    # For a patient merge only the safe patient numbers go into the event. The correction
    # itself keeps the before and after collection facts on the same terms as an ordinary move.
    extra = {}
    if merge is not None:
        before, after = {"patient": left_number}, {"patient": joined.number}
        extra = {"merge": merge.pk}
    record_event(
        actor=current,
        action="case.moved",
        obj=case,
        before={**before, "revision": expected_revision},
        after={**after, "revision": case.revision, "correction": correction.pk, **extra},
        reason=reason,
    )
    for finish in finishing:
        finish(timing[0])
    stages.note(case.pk)  # a screening made for the patient the case left no longer covers it
    return correction


@dataclass(frozen=True)
class _MergeCase:
    pk: int
    number: str
    revision: int
    patient_id: int
    status: str
    closed: bool
    is_demonstration: bool


def cases_of_patient(actor, patient_id, *, lock=False):
    """Project the source record's cases for a merge. Re-read status after any lock wait."""
    from patients.merging import may_merge

    from .selectors import cases_for_patient
    from .status import is_closed, with_status

    if not may_merge(actor):
        raise PermissionDenied
    cases = cases_for_patient(actor, patient_id).order_by("pk")
    if lock:
        list(cases.select_for_update(of=("self",)))
    return tuple(
        _MergeCase(pk, number, revision, patient, status, is_closed(status), demo)
        for pk, number, revision, patient, status, demo in with_status(cases).values_list(
            "pk", "number", "revision", "patient_id", "status", "is_demonstration"
        )
    )


@sensitive_variables()
def move_cases_for_merge(*, actor, merge, listed):
    """Apply the comparison in the merge transaction, under patient and case locks.

    A closed case never changes its patient, collection snapshot, corrections or report.
    It follows the transitive patient link. End emergency uses on affected cases, including
    signed cases whose original patient has just become a merged record.
    """
    from patients.merging import may_merge

    if not may_merge(actor) or actor.pk != merge.merged_by_id:
        raise PermissionDenied
    joined_on = {}
    for row in listed:
        if row.closed:
            finishing = _case_leaving(actor, row.pk, linked_by_merge=True)
            if finishing:
                at, _sequence = _next_in_history(row.pk)
                for finish in finishing:
                    finish(at)
            continue
        case = _held_case(actor, row.pk)
        if case.patient_id != merge.merged_id or case.revision != row.revision:
            raise changed()
        if case.collected_on not in joined_on:
            joined_on[case.collected_on] = hold_case_patient(
                actor=actor, patient_id=merge.kept_id, collected_on=case.collected_on
            )
        if case.is_demonstration != joined_on[case.collected_on].is_demonstration:
            raise ValidationError({"patient": MOVE_DEMONSTRATION})
        _apply_move(
            actor,
            case,
            left_id=merge.merged_id,
            left_number=merge.merged_number,
            joined=joined_on[case.collected_on],
            reason=merge.reason,
            merge=merge,
        )
