"""Drafting a case's diagnosis, part by part.

The case's pathologist (its current assignment, signout.models.Assignment) drafts a diagnosis for
one part or for several parts together, with an optional microscopic description and comment,
changes it, and removes it, until sign-out (a later item). Each save keeps a numbered revision of
the draft (signout.models.DiagnosisRevision): the draft's history. A part is covered by one draft
at a time. Only the case's pathologist writes: a pathologist without the right to sign out
prepares the drafts of a case assigned to them, and the case is then reassigned to the
pathologist who signs. Who reads drafts is signout.permissions (DRAFT_READERS).

Each change holds the acting account (accounts.acting), checks that it holds the Pathologist role
on that reading, locks the case and the parts it names (cases.services.lock_case_parts), reads the
case's current assignment under the case lock (every assignment change takes the case row first,
signout.services), then locks the case's drafts by id and their part links, decides from those
readings alone, and records the change with an attributed audit event in the same transaction, at
READ COMMITTED. A change of a draft names the revision the page showed (`expected_revision`); a
save in between refuses it. Lock order (cases.services): the acting account; the case row FOR
UPDATE and its parts in letter order; the case's assignments by sequence; the case's drafts by id,
then their part links by id.

Patient information. Nothing here reads a patient's details. The diagnosis, microscopic
description and comment are narrative, audited as written; their help says not to repeat a
patient's name or identifiers.
"""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.acting import hold_actors, scope
from cases.models import MAX_PARTS, Case, Part
from cases.services import lock_case_parts
from core.audit import record_event
from core.concurrency import at_read_committed
from histology.status import READY_FOR_REVIEW
from jobs.locks import hold_group_names

from .models import (
    COMMENT_MAX,
    DIAGNOSIS_MAX,
    MICROSCOPIC_MAX,
    Assignment,
    Diagnosis,
    DiagnosisPart,
    DiagnosisRevision,
)
from .permissions import is_pathologist
from .selectors import pathologist_label, stages_before_ready

ISOLATION = "Diagnoses are changed only at READ COMMITTED isolation."
NOT_ALLOWED = "Only an account that holds the Pathologist role drafts a diagnosis."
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


def _lock(current, case_id, part_ids):
    """Under the case lock: the case's parts (those named locked), its pathologist checked, its
    drafts and their links in force locked. Returns (case, parts by id, drafts by id, links in
    force by part id)."""
    try:
        case, _locked = lock_case_parts(actor=current, case_id=case_id, part_ids=part_ids)
    except ValidationError as exc:
        errors = getattr(exc, "error_dict", None) or {}
        if "parts" in errors:
            raise ValidationError({"parts": PART_NOT_IN_CASE}) from exc
        raise ValidationError(NO_CASE) from exc
    # The role once more, read and held after the case lock.
    if not is_pathologist(hold_group_names(current.pk, mode="key share")):
        raise PermissionDenied(NOT_ALLOWED)
    if case.status not in (*stages_before_ready(), READY_FOR_REVIEW):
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
    parts = {part.pk: part for part in Part.objects.filter(case_id=case.pk).order_by("sequence")}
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


def _keep_revision(draft, letters, current, *, removed=False):
    DiagnosisRevision.objects.create(
        diagnosis=draft,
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


def _change_time(draft):
    """The time of a change of `draft`: now, and after the change before it (the database records
    a draft's changes in time order, migration 0005), even where this server's clock is behind the
    one that saved that change."""
    now = timezone.now()
    if now <= draft.updated_at:
        now = draft.updated_at + timedelta(microseconds=1)
    return now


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
):
    """Draft a new diagnosis of case `case_id` for `parts` (ids of its parts), or, with
    `diagnosis_id` and the `expected_revision` the page showed, change a draft: its parts and
    texts. Returns the draft."""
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
        case, case_parts, drafts, links = _lock(current, case_id, part_ids)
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
        now = timezone.now() if draft is None else _change_time(draft)
        if draft is None:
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
                DiagnosisPart.objects.create(diagnosis=draft, part_id=pk, linked_at=now)
            _keep_revision(draft, letters, current)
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
        for pk in held - set(part_ids):
            link = links[pk]
            link.released_at = now
            link.save(update_fields=["released_at"])
        for pk in set(part_ids) - held:
            DiagnosisPart.objects.create(diagnosis=draft, part_id=pk, linked_at=now)
        draft.text, draft.microscopic, draft.comment = text, microscopic, comment
        draft.revision += 1
        draft.updated_at, draft.updated_by = now, current
        draft.save(
            update_fields=["text", "microscopic", "comment", "revision", "updated_at", "updated_by"]
        )
        _keep_revision(draft, letters, current)
        record_event(
            actor=current,
            action="diagnosis.changed",
            obj=draft,
            before=before,
            after=_audited(draft, letters),
        )
        return draft


@transaction.atomic
def remove_diagnosis(*, actor, case_id, diagnosis_id, expected_revision):
    """Remove a draft of case `case_id`; its parts are free for another draft. The removal is the
    draft's last revision. Returns the draft."""
    case_id = _pk(case_id, Case, "case")
    diagnosis_id = _pk(diagnosis_id, Diagnosis, "diagnosis")
    expected_revision = _revision(expected_revision)
    current, readings = _hold(actor)
    with scope(readings):
        if not is_pathologist(hold_group_names(current.pk, mode="key share")):
            raise PermissionDenied(NOT_ALLOWED)
        _case, case_parts, drafts, links = _lock(current, case_id, [])
        draft = drafts.get(diagnosis_id)
        if draft is None:
            raise ValidationError(NO_DRAFT)
        if draft.removed_at is not None:
            raise ValidationError(REMOVED, code="removed")
        _check_revision(draft, expected_revision)
        held = [pk for pk, link in links.items() if link.diagnosis_id == draft.pk]
        letters = _letters(case_parts, held)
        before = _audited(draft, letters)
        now = _change_time(draft)
        for pk in held:
            link = links[pk]
            link.released_at = now
            link.save(update_fields=["released_at"])
        draft.revision += 1
        draft.updated_at, draft.updated_by = now, current
        draft.removed_at, draft.removed_by = now, current
        draft.save(
            update_fields=["revision", "updated_at", "updated_by", "removed_at", "removed_by"]
        )
        _keep_revision(draft, letters, current, removed=True)
        record_event(
            actor=current,
            action="diagnosis.removed",
            obj=draft,
            before=before,
            after=_audited(draft, letters),
        )
        return draft
