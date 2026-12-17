"""Editorial changes hold the actor, any newly selected procedure, then the snippet identity."""

import re

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from catalog.models import Procedure
from core.audit import record_event
from core.concurrency import at_read_committed
from jobs.locks import share_lock

from .models import CODE_FORMAT, CODE_HELP, REASON_MAX, TEXT_MAX, Scope, Snippet, Target
from .permissions import require_scope
from .selectors import manageable

STALE = "This snippet changed after you opened it. Your input has been kept. Reload to review it."
RETIRED = "This snippet is retired. Its text and history are still available."
DUPLICATE = "This code is already used for this field and procedure in the selected scope."


def normalise_code(code):
    if not isinstance(code, str) or re.fullmatch(CODE_FORMAT, code.strip()) is None:
        raise ValidationError({"code": CODE_HELP})
    return code.strip().upper()


@sensitive_variables()
def _plain(field, value, limit):
    if not isinstance(value, str) or not value.strip():
        raise ValidationError({field: "Enter text."})
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValidationError({field: "Remove the character that is not valid text."}) from None
    if "\x00" in value:
        raise ValidationError({field: "Remove the null character."})
    if len(value) > limit:
        raise ValidationError({field: f"Use {limit} characters or fewer."})
    return value


def _current_actor(actor):
    if not at_read_committed():
        raise ValidationError("This change must run at the database's usual write isolation.")
    return hold_actor(actor)


@sensitive_variables()
def _record(actor, snippet, *, text, reason, retired=False, previous=None):
    sequence = 1 if previous is None else previous.sequence + 1
    revision = snippet.revisions.create(
        sequence=sequence, text=text, retired=retired, reason=reason, recorded_by=actor
    )
    action = "created" if previous is None else "retired" if retired else "updated"
    # The editorial history is behind the same ownership gate as the snippet. General audit
    # records the action and attribution without revealing its code, wording or reason.
    record_event(
        actor=actor,
        action=f"snippet.{action}",
        obj=snippet,
        before={"sequence": previous.sequence, "retired": previous.retired} if previous else None,
        after={"sequence": sequence, "retired": retired},
    )
    return revision


@sensitive_variables()
@transaction.atomic
def create_snippet(actor, *, scope, target, code, text, procedure_id=None):
    actor = _current_actor(actor)
    require_scope(actor, scope)
    if target not in Target.values:
        raise ValidationError({"target": "Select a narrative field."})
    code = normalise_code(code)
    text = _plain("text", text, TEXT_MAX)
    if procedure_id is not None:
        if scope != Scope.SHARED or target != Target.GROSS:
            raise ValidationError({"procedure": "Choose a procedure only for shared gross text."})
        if (
            type(procedure_id) is not int
            or not share_lock(Procedure, [procedure_id])
            or not Procedure.objects.filter(pk=procedure_id, is_active=True).exists()
        ):
            raise ValidationError({"procedure": "Select an active procedure."})
    require_scope(actor, scope)
    try:
        with transaction.atomic():
            snippet = Snippet.objects.create(
                owner_id=actor.pk if scope == Scope.PERSONAL else None,
                target=target,
                procedure_id=procedure_id,
                code=code,
            )
    except IntegrityError as exc:
        if getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None) != (
            "snip_code_scope_unique"
        ):
            raise
        raise ValidationError({"code": DUPLICATE}) from None
    _record(actor, snippet, text=text, reason="")
    return snippet


def _lock_edit(actor, snippet_id, expected_revision):
    actor = _current_actor(actor)
    snippet = manageable(actor).select_for_update().get(pk=snippet_id)
    require_scope(actor, snippet.scope)
    current = snippet.revisions.first()
    if current.sequence != expected_revision:
        raise ValidationError(STALE)
    if current.retired:
        raise ValidationError(RETIRED)
    return actor, snippet, current


@sensitive_variables()
@transaction.atomic
def update_snippet(actor, *, snippet_id, expected_revision, text, reason):
    actor, snippet, current = _lock_edit(actor, snippet_id, expected_revision)
    text = _plain("text", text, TEXT_MAX)
    reason = _plain("reason", reason, REASON_MAX)
    if text == current.text:
        raise ValidationError({"text": "Change the text before saving."})
    return _record(actor, snippet, text=text, reason=reason, previous=current)


@sensitive_variables()
@transaction.atomic
def retire_snippet(actor, *, snippet_id, expected_revision, reason):
    actor, snippet, current = _lock_edit(actor, snippet_id, expected_revision)
    reason = _plain("reason", reason, REASON_MAX)
    return _record(actor, snippet, text=current.text, reason=reason, retired=True, previous=current)
