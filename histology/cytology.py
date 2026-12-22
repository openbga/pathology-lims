"""Record a direct slide on a cytology case or a cell block on a non-gynecologic one.

These are the existing material identities. The case lock serializes every writer
of a number. Reposting the same reviewed number can never issue another one.
The screener has no general access to cutting or grossing through these actions.
"""

import json
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actor
from cases import stages
from cases.models import Case, Part
from cases.selectors import open_cases
from catalog.models import StainRevision
from core.concurrency import at_read_committed, one_reading
from custody.material import valid_id
from cytology import gynecology
from cytology.permissions import require_screener
from cytology.workflow import has_workflow, require_workflow
from requisitions.selectors import part_statuses
from requisitions.status import issue_sequence
from signout.models import Assignment

from . import microtomy, services
from .checking import handoffs, histology_work
from .models import CYTOLOGY_KINDS, Slide, Submission
from .status import waiting_to_be_cut_again

STALE = "The case or its preparations changed. Reopen the case and check the current numbers."
HELD = "A requisition hold prevents adding a cell block."
REJECTED = "A rejected part takes no new work."
NO_BLOCK = "This part was recorded as a gross examination only."
NO_METHOD = "Record this part's preparation in the gynecologic history first."


@dataclass(frozen=True)
class PreparationOptions:
    part_id: int
    first_slide: int
    first_block: int
    direct_evidence: str
    block_evidence: str
    slide_reason: str
    block_reason: str
    direct_kind: str


def _facts(user, case_id, *, lock=False):
    """The caller has scoped this open case. Only a keyed digest reaches the form."""
    case = Case.objects.values_list("revision", "patient_id").get(pk=case_id)
    return (
        user.pk,
        case_id,
        case,
        issue_sequence(case_id),
        handoffs(case_id),
        histology_work(case_id, lock=lock),
        Assignment.objects.filter(case_id=case_id).count(),
    )


def _token(facts, part_id, revision, action, first, history_id=None):
    if history_id is not None:
        action = (action, history_id)
    reading = json.dumps([facts, part_id, revision, action, first])
    return salted_hmac("histology.cytology", reading, algorithm="sha256").hexdigest()


def preparation_options(user, case_id):
    """Numbers and action evidence by part, in the same reading as the case page."""
    with one_reading():
        require_screener(user)
        case_id = services._pk(case_id, Case, "case")
        if not open_cases(user).filter(pk=case_id).exists():
            return {}
        gynecologic = gynecology.is_gynecologic(case_id)
        history_id, methods = None, {}
        if gynecologic:
            history_id, methods = gynecology.latest_preparations(case_id)
        elif not has_workflow(case_id):
            return {}
        facts = _facts(user, case_id)
        statuses = part_statuses(user, case_id)
        direct = (
            Slide.objects.filter(part__case_id=case_id, block=None)
            .values("part_id")
            .annotate(last=Max("number"), kept=Count("pk", filter=waiting_to_be_cut_again()))
        )
        numbers = {row["part_id"]: (row["last"] + 1, row["kept"]) for row in direct}
        parts = (
            Part.objects.filter(case_id=case_id)
            .order_by("sequence")
            .values_list("pk", "revision", "grossing__submission")
        )
        result = {}
        for pk, revision, submission in parts:
            status = statuses[pk]
            direct_kind = methods.get(pk, "")
            first_slide, kept = numbers.get(pk, (1, 0))
            # Block numbers run from 1 without gaps, including withdrawn blocks.
            first_block = status.blocks + 1
            slide_reason = block_reason = ""
            if status.rejected:
                slide_reason = block_reason = REJECTED
            else:
                if gynecologic and not direct_kind:
                    slide_reason = NO_METHOD
                elif first_slide > microtomy.MAX_SLIDE_NUMBER:
                    slide_reason = microtomy.NUMBERS_FULL
                elif first_slide + kept > microtomy.MAX_SLIDE_NUMBER:
                    slide_reason = "The remaining slide numbers are reserved for replacements."
                if gynecologic:
                    block_reason = services.DIRECT_ONLY
                elif status.holding:
                    block_reason = HELD
                elif submission == Submission.NONE:
                    block_reason = NO_BLOCK
                elif first_block > services.MAX_BLOCK_NUMBER:
                    block_reason = services.NUMBERS_FULL
            result[pk] = PreparationOptions(
                part_id=pk,
                first_slide=first_slide,
                first_block=first_block,
                direct_evidence=""
                if slide_reason
                else _token(facts, pk, revision, "slide", first_slide, history_id),
                block_evidence=""
                if block_reason
                else _token(facts, pk, revision, "block", first_block),
                slide_reason=slide_reason,
                block_reason=block_reason,
                direct_kind=direct_kind,
            )
        return result


def _hold(actor):
    if not at_read_committed():
        raise ValidationError("Preparations are recorded only at READ COMMITTED isolation.")
    current = hold_actor(actor) if valid_id(getattr(actor, "pk", None)) else None
    if current is None:
        raise PermissionDenied
    require_screener(current)
    return current


def _source(current, case_id, part_id, action, evidence, *, kind=None):
    case_id = services._pk(case_id, Case, "case")
    part_id = services._pk(part_id, Part, "part")
    case, part = services._lock_part(current, case_id, part_id, grossing=action == "block")
    require_screener(current)
    history_id = None
    if action == "slide" and gynecology.is_gynecologic(case.pk):
        history_id, methods = gynecology.latest_preparations(case.pk)
        if part.pk not in methods:
            raise ValidationError(NO_METHOD, code="workflow")
    else:
        require_workflow(case.pk)
    if action == "block":
        grossing = services._locked_grossing(part)
        if grossing and grossing.submission == Submission.NONE:
            raise ValidationError(NO_BLOCK)
        first = services._next_number(part)
    else:
        first = microtomy._next_number(part, None)
    facts = _facts(current, case.pk, lock=True)
    expected = _token(facts, part.pk, part.revision, action, first, history_id)
    if not isinstance(evidence, str) or not constant_time_compare(evidence, expected):
        raise ValidationError(STALE, code="stale")
    if history_id is not None and kind != methods[part.pk]:
        raise ValidationError({"kind": "Use the preparation recorded for this part."})
    return part, first


@sensitive_variables()
@transaction.atomic
@stages.follow
def record_direct(*, actor, case_id, part_id, evidence, kind, stain_revision_id):
    """Record a single direct preparation against the exact catalog choice reviewed."""
    current = _hold(actor)
    kind = microtomy._kind(kind, CYTOLOGY_KINDS)
    revision_id = services._pk(stain_revision_id, StainRevision, "stain_revision_id")
    stain_id = (
        StainRevision.objects.filter(pk=revision_id).values_list("stain_id", flat=True).first()
    )
    if stain_id is None:
        raise ValidationError({"stain_revision_id": microtomy.STAIN_NOT_OFFERED})
    microtomy._hold_stains([stain_id])
    part, first = _source(current, case_id, part_id, "slide", evidence, kind=kind)
    revision = microtomy._revision(stain_id)
    if revision.pk != revision_id:
        raise ValidationError("The stain changed. Review the current revision.", code="stale")
    microtomy._keep_room(part.pk, None, first, 1)
    return microtomy._make(current, part, None, kind, revision, first, 1, timezone.now())[0]


@sensitive_variables()
@transaction.atomic
@stages.follow
def record_cell_block(*, actor, case_id, part_id, evidence, content_note):
    """Add the part's next block, without creating or changing a grossing record."""
    current = _hold(actor)
    notes = services._notes([content_note], field="content_note")
    part, first = _source(current, case_id, part_id, "block", evidence)
    return services._create_blocks(current, part, notes, first, timezone.now())[0]
