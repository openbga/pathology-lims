"""Drafting a case's diagnosis, part by part.

The case's pathologist (its current assignment, signout.models.Assignment) drafts a diagnosis for
one part or for several parts together, with an optional microscopic description and comment,
changes it, and removes it, until sign-out (a later item). Each save keeps a numbered revision of
the draft (signout.models.DiagnosisRevision): the draft's history. A part is covered by one draft
at a time. Only the case's pathologist writes. Gynecologic cytology has no diagnosis step.
On the non-gynecologic workflow the pathologist must also hold Can sign out cases
and return evidence of the material and screening they saw. Elsewhere a
pathologist without the right to sign out may still prepare drafts for a colleague to sign.
Who reads drafts is signout.permissions (DRAFT_READERS).

Each change holds the acting account (accounts.acting), checks that it holds the Pathologist role
on that reading, locks the case and the parts it names (cases.services.lock_case_parts), reads the
case's current assignment under the case lock (every assignment change takes the case row first,
signout.services), then locks the case's drafts by id and their part links, decides from those
readings alone, and records the change with an attributed audit event in the same transaction, at
READ COMMITTED. A change of a draft names the revision the page showed (`expected_revision`); a
save in between refuses it. The lock order follows cases.services. After the acting account,
hold a consultation's referring directory as at sign-out. Then lock the case row FOR UPDATE
and its parts in letter order, the case's assignments by sequence, the case's drafts by id
and their part links by id.

One clock per change, ordered by sequence. Each change (add, change, remove) has one time, read
once after those locks from the database's clock (statement_timestamp(), as
emergency.access.decision_time): the draft's `updated_at` (and `created_at` or `removed_at`), the
links it releases and makes, its revision's `saved_at`, and the `updated_at` its audit event
records. When that clock reads earlier than the case's latest revision (a clock set back), the
change takes the latest revision's time, a tie: never a moment later made up to be different.
The order of a draft's changes is their revision numbers, and links name the changes that made and
released them by number (`linked_in`, `released_in`); the order of the case's draft history is its
revisions' `case_sequence`, the case's next number taken under the case lock, so a draft that
reuses a part follows the removal that freed it whatever the times say. The audit event's own
`occurred_at` is the server's clock when it is written (core.audit), within the change's
transaction.

The database keeps the same rules (signout.models.Diagnosis; migrations 0004 and 0005) and checks
some of them at commit. A change runs those checks before it returns, in a savepoint of its own,
naming them (DRAFT_RULES) so that the caller's other constraints keep their mode; a refusal there
(a rule this module missed, or rows written by other means) undoes the change and is said as an
ordinary refusal (REFUSED), never a server error.

Patient information. Nothing here reads a patient's details. The diagnosis, microscopic
description and comment are narrative, audited as written; their help says not to repeat a
patient's name or identifiers.
"""

import logging
from contextlib import contextmanager

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max, OuterRef, Subquery
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from accounts.acting import hold_actors, scope
from accounts.models import User
from accounts.roles import SIGN_OUT_CAPABILITY, require_capability
from cases.models import MAX_PARTS, Case, CaseCorrection, CorrectionKind, Part
from cases.selectors import readable_cases
from cases.services import CANCELLED, closed_stage, lock_case_parts
from cases.status import CANCELLED as CANCELLED_STAGE
from cases.status import with_status
from consultations import reporting
from core.audit import record_event
from core.concurrency import at_read_committed, one_reading
from cytology import gynecology
from histology.checking import handoffs, histology_work
from intraoperative import reporting as operative
from jobs.locks import hold_group_names
from reports import cytology
from requisitions.status import issue_sequence

from .models import (
    COMMENT_MAX,
    DIAGNOSIS_MAX,
    MICROSCOPIC_MAX,
    Assignment,
    Diagnosis,
    DiagnosisPart,
    DiagnosisRevision,
)
from .permissions import GYNECOLOGY_UNAVAILABLE, is_pathologist, own_roles
from .selectors import pathologist_label, review_stages

logger = logging.getLogger(__name__)

ISOLATION = "Diagnoses are changed only at READ COMMITTED isolation."
NOT_ALLOWED = "Only an account that holds the Pathologist role drafts a diagnosis."
NEEDS_SIGN_OUT = "Drafting a diagnosis for this cytology case requires Can sign out cases."
REVIEW_CHANGED = (
    "The case or its screening changed, or this form is out of date. "
    "Nothing was saved. Review the current preparations and screening before trying again."
)
NOT_A_RECORD = "Choose a record from the list."
NOT_TEXT = "Give this as text."
NOT_A_NUMBER = "Give a whole number."
NO_CASE = "Choose a case you may open."
NOT_OPEN = "This case is past review: its diagnosis is no longer drafted here."
NOT_ASSIGNED = "This case has no pathologist. Take it, or ask for it to be assigned to you, first."
NOT_YOURS = "This case is assigned to {person}: only the case's pathologist drafts its diagnosis."
NO_PARTS = "Choose at least one part."
PART_TWICE = "Name each part once."
PART_NOT_IN_CASE = "A part you chose is not in this case."
PART_COVERED = "Part {part} is covered by another diagnosis of this case already."
TEXT_REQUIRED = "Give the diagnosis."
TOO_LONG = "Keep this to {limit} characters."
NO_DRAFT = "This diagnosis is not a draft of this case."
REMOVED = "This diagnosis was removed: it is no longer changed."
MOVED = (
    "This diagnosis was saved again after this page was drawn (revision {now}, by {person} at "
    "{time}). Nothing was saved; compare it with what you typed and save again."
)
NO_CHANGE = "Nothing was changed: the diagnosis, parts and texts are as saved."
REFUSED = (
    "Nothing was saved: the change does not agree with the draft's saved history, and the "
    "database refused it. Open the case again; if it is refused again, tell your administrator."
)


def _read_committed():
    if not at_read_committed():
        raise ValidationError(ISOLATION)


def _pk(value, model, name):
    if hasattr(value, "_meta"):
        if not isinstance(value, model) or type(value.pk) is not int:
            raise ValidationError({name: NOT_A_RECORD})
        return value.pk
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValidationError({name: NOT_A_RECORD})
    return value


def _part_ids(parts):
    if isinstance(parts, (str, bytes)) or parts is None:
        raise ValidationError({"parts": NOT_A_RECORD})
    try:
        given = list(parts)  # read once
    except TypeError as exc:
        raise ValidationError({"parts": NOT_A_RECORD}) from exc
    ids = [_pk(item, Part, "parts") for item in given]
    if not ids:
        raise ValidationError({"parts": NO_PARTS})
    if len(ids) > MAX_PARTS:
        raise ValidationError({"parts": PART_NOT_IN_CASE})
    if len(set(ids)) != len(ids):
        raise ValidationError({"parts": PART_TWICE})
    return ids


def _text(name, value, limit, *, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError({name: NOT_TEXT})
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if required and not value:
        raise ValidationError({name: TEXT_REQUIRED})
    if len(value) > limit:
        raise ValidationError({name: TOO_LONG.format(limit=limit)})
    return value


def _revision(value):
    if type(value) is not int or not 1 <= value <= 2**31 - 1:
        raise ValidationError({"expected_revision": NOT_A_NUMBER})
    return value


def _when(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M")


def _hold(actor):
    _read_committed()
    readings = hold_actors([actor]) if getattr(actor, "pk", None) else []
    current = readings[0] if readings else None
    if current is None:
        raise PermissionDenied(NOT_ALLOWED)
    return current, readings


def patient_context(actor_id, case_id, diagnosis_id):
    """An opaque claim to the patient assignment and its latest move, including a merge move."""
    last_move = CaseCorrection.objects.filter(
        case_id=OuterRef("pk"), kind=CorrectionKind.MOVE
    ).order_by("-sequence")
    patient_id, move_id = (
        Case.objects.filter(pk=case_id)
        .annotate(last_move=Subquery(last_move.values("pk")[:1]))
        .values_list("patient_id", "last_move")
        .get()
    )
    state = (actor_id, case_id, diagnosis_id, patient_id, move_id)
    return salted_hmac(
        "signout.diagnosis.patient_context", repr(state), algorithm="sha256"
    ).hexdigest()


def matches_patient_context(expected, actor_id, case_id, diagnosis_id):
    return (
        isinstance(expected, str)
        and len(expected) == 64
        and constant_time_compare(expected, patient_context(actor_id, case_id, diagnosis_id))
    )


def needs_review(facts):
    return (
        facts.cytology_workflow or facts.consultation_workflow or bool(facts.intraoperative_count)
    )


def _review_state(
    reader,
    case_id,
    revision,
    assignment_id,
    work,
    *,
    consultation,
    intraoperative,
    held_source=None,
):
    """One case reading, repeated under the material locks. Appends also catch undone work.

    Correcting a part advances the part's own revision. Every screening or correction,
    including a void, advances histology_work. A transfer back creates a new assignment.
    """
    if consultation:
        evidence = reporting.evidence(reader, case_id, held_source=held_source)
    elif intraoperative:
        evidence = operative.evidence(case_id)
    else:
        evidence = cytology.material_history(case_id)
    return (
        patient_context(reader.pk, case_id, None),
        revision,
        assignment_id,
        tuple(Part.objects.filter(case_id=case_id).order_by("pk").values_list("pk", "revision")),
        issue_sequence(case_id),
        handoffs(case_id),
        work,
        evidence,
        DiagnosisRevision.objects.filter(case_id=case_id).aggregate(last=Max("case_sequence"))[
            "last"
        ],
    )


def _review_case(reader, case_id):
    return with_status(readable_cases(reader).filter(pk=case_id)).filter(
        status__in=review_stages(),
        assignments__pathologist=reader,
        assignments__replaced_by__isnull=True,
    )


@one_reading()
def _review_reading(user, case_id):
    reader = User.objects.filter(pk=getattr(user, "pk", None)).first()
    if reader is None or not is_pathologist(own_roles(reader)):
        raise PermissionDenied(NOT_ALLOWED)
    row = (
        _review_case(reader, case_id)
        .values_list(
            "revision",
            "assignments__pk",
            "consultation__pk",
            "cytology_workflow__pk",
            operative.has_history(),
        )
        .first()
    )
    if row is None:
        raise PermissionDenied(NO_CASE)
    revision, assignment, consultation, workflow, intraoperative = row
    if not (workflow or consultation or intraoperative):
        raise PermissionDenied(NO_CASE)
    if workflow:
        require_capability(reader, SIGN_OUT_CAPABILITY)
    return _review_state(
        reader,
        case_id,
        revision,
        assignment,
        histology_work(case_id),
        consultation=consultation is not None,
        intraoperative=intraoperative,
    )


def _review_token(state, diagnosis_id, removing):
    return salted_hmac(
        "signout.diagnosis.review", repr((state, diagnosis_id, removing)), algorithm="sha256"
    ).hexdigest()


def review_evidence(user, case_id, diagnosis_id=None, *, removing=False):
    """Opaque evidence for one draft action, from the editor's reading."""
    return _review_token(_review_reading(user, case_id), diagnosis_id, removing)


def removal_confirmations(user, facts, drafts):
    """The shared confirmation dialog posts one hidden field. Read the case once for all drafts."""
    if not needs_review(facts) or not drafts:
        return [(draft, draft.revision) for draft in drafts]
    state = _review_reading(user, facts.pk)
    return [(draft, f"{draft.revision}.{_review_token(state, draft.pk, True)}") for draft in drafts]


def _lock(current, case_id, part_ids, *, diagnosis_id, expected_review, removing=False):
    """Under the case lock: the case's parts (those named locked), its pathologist checked, its
    drafts and their links in force locked. Returns (case, parts by id, drafts by id, links in
    force by part id)."""
    # Only a reviewable consultation needs directory locks. Decide refusals after
    # taking Case so that a closure or reassignment still gets its usual explanation.
    has_review = isinstance(expected_review, str) and len(expected_review) == 64
    held_source = None
    if has_review and reporting.marked(case_id):
        held_source = reporting.hold_draft_source(_review_case(current, case_id))
    try:
        case, _locked = lock_case_parts(actor=current, case_id=case_id, part_ids=part_ids)
    except ValidationError as exc:
        errors = getattr(exc, "error_dict", None) or {}
        if "parts" in errors:
            raise ValidationError({"parts": PART_NOT_IN_CASE}) from exc
        stage = closed_stage(exc)  # a closed case (cases.services.refuse_closed), by its stage
        if stage == CANCELLED_STAGE:  # cancelled (cases.corrections): nothing more is drafted
            raise ValidationError(CANCELLED, code="cancelled") from exc
        if stage is not None:  # another closed stage (Signed out): past review
            raise ValidationError(NOT_OPEN, code="not_open") from exc
        raise ValidationError(NO_CASE) from exc
    if gynecology.is_gynecologic(case.pk):
        raise ValidationError(GYNECOLOGY_UNAVAILABLE, code="workflow")
    # Hold the marked case's material and screening heads in the same order as sign-out.
    workflow = cytology.hold_material(case.pk)
    consultation = reporting.marked(case.pk)
    intraoperative = operative.marked(case.pk)
    if consultation or intraoperative:
        reporting.hold_material(case.pk)
    reviewed = workflow or consultation or intraoperative
    work = histology_work(case.pk, lock=True) if reviewed else None
    # Role and grant from the held account after waiting for the case and material.
    if not is_pathologist(hold_group_names(current.pk, mode="key share")):
        raise PermissionDenied(NOT_ALLOWED)
    if workflow:
        require_capability(current, SIGN_OUT_CAPABILITY)
    if case.status not in review_stages():
        raise ValidationError(NOT_OPEN, code="not_open")
    assignment = (
        Assignment.objects.filter(case_id=case.pk, replaced_by__isnull=True)
        .select_related("pathologist")
        .first()
    )
    if assignment is None:
        raise ValidationError(NOT_ASSIGNED, code="not_assigned")
    if assignment.pathologist_id != current.pk:
        raise ValidationError(
            NOT_YOURS.format(person=pathologist_label(assignment.pathologist)), code="not_yours"
        )
    if reviewed:
        changed = reporting.REVIEW_CHANGED if consultation else REVIEW_CHANGED
        if intraoperative:
            changed = operative.REVIEW_CHANGED
        if not has_review or (consultation and held_source is None):
            raise ValidationError(changed, code="stale")
        state = _review_state(
            current,
            case.pk,
            case.revision,
            assignment.pk,
            work,
            consultation=consultation,
            intraoperative=intraoperative,
            held_source=held_source,
        )
        if not constant_time_compare(expected_review, _review_token(state, diagnosis_id, removing)):
            raise ValidationError(changed, code="stale")
    parts = {
        part.pk: part
        for part in Part.objects.filter(case_id=case.pk, rejection__isnull=True)
        .only("pk", "sequence", "designator")
        .order_by("sequence")
    }
    if part_ids and not set(part_ids).issubset(parts):
        raise ValidationError({"parts": "A rejected part cannot be included in a diagnosis."})
    drafts = {
        draft.pk: draft
        for draft in Diagnosis.objects.filter(case_id=case.pk)
        .select_related("updated_by")
        .order_by("pk")
        .select_for_update(of=("self",))
    }
    links = {
        link.part_id: link
        for link in DiagnosisPart.objects.filter(
            diagnosis__case_id=case.pk, released_at__isnull=True
        )
        .order_by("pk")
        .select_for_update(of=("self",))
    }
    return case, parts, drafts, links


def _letters(parts, ids):
    return ", ".join(
        part.designator for part in sorted((parts[pk] for pk in ids), key=lambda p: p.sequence)
    )


def _audited(draft, letters):
    return {
        "case": draft.case_id,
        "parts": letters,
        "diagnosis": draft.text,
        "microscopic": draft.microscopic,
        "comment": draft.comment,
        "revision": draft.revision,
        "updated_at": draft.updated_at.isoformat(),
        "removed_at": draft.removed_at.isoformat() if draft.removed_at else None,
    }


def _keep_revision(draft, letters, current, sequence, *, removed=False):
    DiagnosisRevision.objects.create(
        diagnosis=draft,
        case_id=draft.case_id,
        case_sequence=sequence,
        number=draft.revision,
        text=draft.text,
        microscopic=draft.microscopic,
        comment=draft.comment,
        parts=letters,
        removed=removed,
        saved_at=draft.updated_at,
        saved_by=current,
    )


def _check_revision(draft, expected):
    if draft.revision != expected:
        raise ValidationError(
            MOVED.format(
                now=draft.revision,
                person=pathologist_label(draft.updated_by),
                time=_when(draft.updated_at),
            ),
            code="moved",
        )


def _database_clock():
    """The database's clock now: statement_timestamp() of its own statement."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT statement_timestamp()")
        return cursor.fetchone()[0]


def _moment(case_id):
    """(time, case sequence) of a change of a draft of case `case_id`, read once, under the case
    lock: the database's clock, or the time of the case's latest revision where the clock reads
    earlier (a tie); and the case's next history number."""
    now = _database_clock()
    latest = DiagnosisRevision.objects.filter(case_id=case_id).aggregate(
        at=Max("saved_at"), sequence=Max("case_sequence")
    )
    if latest["at"] is not None and now < latest["at"]:
        now = latest["at"]
    return now, (latest["sequence"] or 0) + 1


def _sqlstate(exc):
    return getattr(exc.__cause__, "sqlstate", None) or ""


# The database's deferred rules of a draft (migration 0005), by name: a change of a draft and its
# revision agree, a revision follows its change, a link follows the changes that made and
# released it.
DRAFT_RULES = (
    "signout_diagnosis_change_is_saved",
    "signout_diagnosisrevision_follows_change",
    "signout_diagnosispart_follows_change",
)
DEFER_DRAFT_RULES = f"SET CONSTRAINTS {', '.join(DRAFT_RULES)} DEFERRED"


@contextmanager
def _checked():
    """The writes of one change, in a savepoint, with the database's deferred rules of a draft
    checked at its end. Only those rules, by name (DRAFT_RULES): deferred while the change is
    written (a caller may have set every constraint immediate), checked one by one at the end
    (SET CONSTRAINTS <rule> IMMEDIATE), then deferred again, as a transaction starts. The caller's
    other constraints keep their mode and their pending checks; a refusal rolls back the savepoint
    with the modes it set. A rule the database refuses (SQLSTATE class 23, integrity) undoes the
    writes and is a refusal like the service's own (REFUSED); the transaction goes on. The log
    names the rule by its SQLSTATE and its constraint or trigger, never by the database's message,
    which may repeat the row's values."""
    checking = None
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(DEFER_DRAFT_RULES)
            yield
            with connection.cursor() as cursor:
                for checking in DRAFT_RULES:
                    cursor.execute(f"SET CONSTRAINTS {checking} IMMEDIATE")
                checking = None
                cursor.execute(DEFER_DRAFT_RULES)
    except IntegrityError as exc:
        sqlstate = _sqlstate(exc)
        if not sqlstate.startswith("23"):
            raise
        # A constraint, or a trigger that names itself (0005), is the error's constraint name; a
        # deferred rule is the one being checked.
        rule = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None) or checking
        logger.warning("diagnosis.refused_by_database sqlstate=%s constraint=%s", sqlstate, rule)
        raise ValidationError(REFUSED, code="refused") from exc


@transaction.atomic
def save_diagnosis(
    *,
    actor,
    case_id,
    parts,
    text,
    microscopic="",
    comment="",
    diagnosis_id=None,
    expected_revision=None,
    expected_patient_context=None,
    expected_review=None,
):
    """Draft a new diagnosis of case `case_id` for `parts` (ids of its parts), or, with
    `diagnosis_id` and the `expected_revision` the page showed, change a draft: its parts and
    texts. Browser submissions also carry an opaque patient context from the editor.
    Returns the draft."""
    case_id = _pk(case_id, Case, "case")
    if diagnosis_id is not None:
        diagnosis_id = _pk(diagnosis_id, Diagnosis, "diagnosis")
        expected_revision = _revision(expected_revision)
    elif expected_revision is not None:
        raise ValidationError({"expected_revision": NOT_A_NUMBER})
    part_ids = _part_ids(parts)
    text = _text("text", text, DIAGNOSIS_MAX, required=True)
    microscopic = _text("microscopic", microscopic, MICROSCOPIC_MAX)
    comment = _text("comment", comment, COMMENT_MAX)
    current, readings = _hold(actor)
    with scope(readings):
        if not is_pathologist(hold_group_names(current.pk, mode="key share")):
            raise PermissionDenied(NOT_ALLOWED)
        case, case_parts, drafts, links = _lock(
            current, case_id, part_ids, diagnosis_id=diagnosis_id, expected_review=expected_review
        )
        if expected_patient_context is not None and not matches_patient_context(
            expected_patient_context, current.pk, case_id, diagnosis_id
        ):
            raise ValidationError(
                "Review the current case before drafting.", code="patient_context_changed"
            )
        draft = None
        if diagnosis_id is not None:
            draft = drafts.get(diagnosis_id)
            if draft is None:
                raise ValidationError(NO_DRAFT)
            if draft.removed_at is not None:
                raise ValidationError(REMOVED, code="removed")
            _check_revision(draft, expected_revision)
        for pk in sorted(part_ids, key=lambda pk: case_parts[pk].sequence):
            link = links.get(pk)
            if link is not None and (draft is None or link.diagnosis_id != draft.pk):
                raise ValidationError(
                    {"parts": PART_COVERED.format(part=case_parts[pk].designator)}
                )
        letters = _letters(case_parts, part_ids)
        if draft is None:
            now, sequence = _moment(case.pk)
            with _checked():
                # Its creation is its first revision: one author, one time.
                draft = Diagnosis.objects.create(
                    case_id=case.pk,
                    text=text,
                    microscopic=microscopic,
                    comment=comment,
                    created_at=now,
                    created_by=current,
                    updated_at=now,
                    updated_by=current,
                )
                for pk in part_ids:
                    DiagnosisPart.objects.create(
                        diagnosis=draft, part_id=pk, linked_in=1, linked_at=now
                    )
                _keep_revision(draft, letters, current, sequence)
                record_event(
                    actor=current,
                    action="diagnosis.drafted",
                    obj=draft,
                    after=_audited(draft, letters),
                )
            return draft
        held = {pk for pk, link in links.items() if link.diagnosis_id == draft.pk}
        if held == set(part_ids) and (draft.text, draft.microscopic, draft.comment) == (
            text,
            microscopic,
            comment,
        ):
            raise ValidationError(NO_CHANGE)
        before = _audited(draft, _letters(case_parts, held))
        now, sequence = _moment(case.pk)
        number = draft.revision + 1
        with _checked():
            for pk in held - set(part_ids):
                link = links[pk]
                link.released_in, link.released_at = number, now
                link.save(update_fields=["released_in", "released_at"])
            for pk in set(part_ids) - held:
                DiagnosisPart.objects.create(
                    diagnosis=draft, part_id=pk, linked_in=number, linked_at=now
                )
            draft.text, draft.microscopic, draft.comment = text, microscopic, comment
            draft.revision = number
            draft.updated_at, draft.updated_by = now, current
            draft.save(
                update_fields=[
                    "text",
                    "microscopic",
                    "comment",
                    "revision",
                    "updated_at",
                    "updated_by",
                ]
            )
            _keep_revision(draft, letters, current, sequence)
            record_event(
                actor=current,
                action="diagnosis.changed",
                obj=draft,
                before=before,
                after=_audited(draft, letters),
            )
        return draft


@transaction.atomic
def remove_diagnosis(*, actor, case_id, diagnosis_id, expected_revision, expected_review=None):
    """Remove a draft of case `case_id`; its parts are free for another draft. The removal is the
    draft's last revision. Returns the draft."""
    case_id = _pk(case_id, Case, "case")
    diagnosis_id = _pk(diagnosis_id, Diagnosis, "diagnosis")
    expected_revision = _revision(expected_revision)
    current, readings = _hold(actor)
    with scope(readings):
        if not is_pathologist(hold_group_names(current.pk, mode="key share")):
            raise PermissionDenied(NOT_ALLOWED)
        case, case_parts, drafts, links = _lock(
            current,
            case_id,
            [],
            diagnosis_id=diagnosis_id,
            expected_review=expected_review,
            removing=True,
        )
        draft = drafts.get(diagnosis_id)
        if draft is None:
            raise ValidationError(NO_DRAFT)
        if draft.removed_at is not None:
            raise ValidationError(REMOVED, code="removed")
        _check_revision(draft, expected_revision)
        held = [pk for pk, link in links.items() if link.diagnosis_id == draft.pk]
        letters = _letters(case_parts, held)
        before = _audited(draft, letters)
        now, sequence = _moment(case.pk)
        number = draft.revision + 1
        with _checked():
            for pk in held:
                link = links[pk]
                link.released_in, link.released_at = number, now
                link.save(update_fields=["released_in", "released_at"])
            draft.revision = number
            draft.updated_at, draft.updated_by = now, current
            draft.removed_at, draft.removed_by = now, current
            draft.save(
                update_fields=["revision", "updated_at", "updated_by", "removed_at", "removed_by"]
            )
            _keep_revision(draft, letters, current, sequence, removed=True)
            record_event(
                actor=current,
                action="diagnosis.removed",
                obj=draft,
                before=before,
                after=_audited(draft, letters),
            )
        return draft
