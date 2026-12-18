"""Record one staff decision about a pair of issued findings, without signing a report."""

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from accounts.acting import holding
from accounts.models import User
from cases.models import Case, Part
from cases.selectors import readable_cases
from catalog.models import CaseType
from clients.models import IdentifierScheme
from core.audit import record_event
from core.concurrency import at_read_committed
from core.patient_information import may_view
from core.signoffs import name_of
from custody.material import valid_id
from jobs.locks import share_lock
from patients.models import Patient
from patients.services import IDENTIFIERS_LOCK
from reports import amendments, content, referrals
from reports.models import (
    AMENDMENT_REASON_MAX,
    AmendmentCategory,
    AmendmentDraft,
    AmendmentRevision,
    Report,
)
from reports.rules import checked_text

from .correlation_models import CAUSE_MAX, REASON_MAX
from .correlation_selectors import _history, _pair, _rows
from .models import CorrelationKind, CorrelationOutcome, CorrelationReview
from .permissions import can_correlate


def _stale():
    raise ValidationError(
        "The cases, reports or review changed. Reopen this pair and check the latest entries.",
        code="stale",
    )


def _read(actor, trigger_id, peer_id, evidence):
    row = _rows(actor).filter(trigger_id=trigger_id, peer_id=peer_id, current=True).first()
    if row is None:
        _stale()
    pair = _pair(actor, row)
    if not constant_time_compare(pair.evidence(actor), evidence):
        _stale()
    return row, pair


@sensitive_variables()
def _target(pair, outcome, cause, affects_care, target_id):
    if outcome not in CorrelationOutcome.values or (
        outcome == CorrelationOutcome.UNRELATED and pair.kind != CorrelationKind.HISTOLOGY
    ):
        raise ValidationError({"outcome": "Choose an outcome for this review."})
    if outcome != CorrelationOutcome.AGREEMENT and not cause:
        raise ValidationError({"cause": "Give the cause or explain why the cases are unrelated."})
    if outcome in (CorrelationOutcome.MINOR, CorrelationOutcome.MAJOR):
        if type(affects_care) is not bool:
            raise ValidationError({"affects_care": "Say whether the discrepancy affects care."})
    elif affects_care is not None:
        raise ValidationError({"affects_care": "Only a discrepancy has an effect on care."})
    if not affects_care:
        if target_id is not None:
            raise ValidationError({"target_id": "Leave the amendment target blank."})
        return None
    if not pair.can_amend:
        raise PermissionDenied(amendments.NOT_ALLOWED)
    if pair.kind == CorrelationKind.LOOKBACK and target_id is None:
        return pair.peer
    if valid_id(target_id):
        if target_id == pair.peer.side.source.pk:
            return pair.peer
        if pair.kind == CorrelationKind.HISTOLOGY and target_id == pair.trigger.side.source.pk:
            return pair.trigger
    raise ValidationError({"target_id": "Choose the affected report from this review."})


@sensitive_variables()
def _opening(target, category_id, category_revision, reason, reuse_draft):
    if type(reuse_draft) is not bool:
        raise ValidationError({"reuse_draft": "Confirm whether to use the existing draft."})
    if target is None:
        if category_id is not None or category_revision is not None or reason or reuse_draft:
            raise ValidationError("Leave the amendment fields blank for this outcome.")
        return None
    if target.side.amendment_blocked:
        raise PermissionDenied
    draft = target.draft
    if draft:
        if not reuse_draft:
            raise ValidationError({"reuse_draft": "Confirm use of your existing draft."})
        if category_id is not None or category_revision is not None or reason:
            raise ValidationError("Resume the draft without changing its category or reason.")
        if not draft.active or draft.active_revision != draft.category_revision:
            raise ValidationError("Update the category in your amendment before continuing.")
        return draft.category_id
    if reuse_draft:
        _stale()
    if not valid_id(category_id) or not valid_id(category_revision) or category_revision >= 2**31:
        raise ValidationError({"category": amendments.CATEGORY_CHANGED})
    if not reason:
        raise ValidationError({"amendment_reason": "Give the reason clients will see."})
    return category_id


def _hold(actor, pair, target, category_id):
    """Serialize with merges, signatures, openings and review changes in case lock order."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock_shared(%s, %s)", list(IDENTIFIERS_LOCK))
    if target:
        # hold_sources takes the target patient. Pre-hold its schemes and *all*
        # patients in key order, including a survivor neither case currently names.
        sources = content.sources_of(target.side.case_id)
        if sources is None:
            _stale()
        share_lock(IdentifierScheme, sources.scheme_ids)
    sides = (pair.trigger, pair.peer)
    share_lock(Patient, [pair.family[0], *(state.side.patient_id for state in sides)])
    if target and content.hold_sources(target.side.case_id) != sources:
        _stale()
    share_lock(CaseType, [state.case_type_id for state in sides])
    if target:
        share_lock(AmendmentCategory, [category_id])
    ids = [state.side.case_id for state in sides]
    held = list(
        Case.objects.filter(pk__in=ids)
        .filter(pk__in=readable_cases(actor))
        .select_for_update()
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    if held != sorted(ids):
        _stale()
    if target:
        list(
            Part.objects.filter(case_id=target.side.case_id)
            .order_by("sequence")
            .select_for_update()
            .values_list("pk", flat=True)
        )
    list(
        Report.objects.filter(case_id__in=ids)
        .order_by("case_id")
        .select_for_update()
        .values_list("pk", flat=True)
    )
    if target and target.draft:
        AmendmentDraft.objects.select_for_update().get(pk=target.draft.pk)


@sensitive_variables()
def _amend(actor, target, category_id, category_revision, reason):
    side, draft = target.side, target.draft
    if draft and not may_view(actor):
        if (
            draft.restricted
            or referrals.amendment_review(
                actor, side.case_id, side.source.pk, offer_choice=False
            ).required
        ):
            raise PermissionDenied
    opened = amendments.open_amendment(
        actor=actor,
        case_id=side.case_id,
        target_id=side.source.pk,
        category_id=category_id,
        category_revision=draft.category_revision if draft else category_revision,
        reason=reason,
    )
    current = (
        AmendmentRevision.objects.filter(draft=opened)
        .order_by("-revision")
        .values_list("pk", "revision")
        .first()
    )
    if current is None or (
        (draft and (draft.pk != opened.pk or draft.head_id != current[0]))
        or (not draft and current[1] != 1)
    ):
        _stale()
    return opened, current[0]


def _audit(row):
    return {
        "trigger": row.trigger_id,
        "peer": row.peer_id,
        "trigger_source": row.trigger_source_id,
        "peer_source": row.peer_source_id,
        "trigger_latest": row.trigger_latest_id,
        "peer_latest": row.peer_latest_id,
        "number": row.number,
        "previous": row.previous_id,
        "draft": row.draft_id,
        "amendment_revision": row.amendment_revision_id,
    }


@sensitive_variables()
def _append(actor, pair, **values):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT nextval(pg_get_serial_sequence(%s, 'id'))", [CorrelationReview._meta.db_table]
        )
        pk = cursor.fetchone()[0]
    left, right = pair.trigger.side, pair.peer.side
    row = CorrelationReview(
        pk=pk,
        trigger_id=left.origin.pk,
        peer_id=right.origin.pk,
        trigger_case_id=left.case_id,
        peer_case_id=right.case_id,
        trigger_patient_id=left.patient_id,
        peer_patient_id=right.patient_id,
        trigger_source_id=left.source.pk,
        peer_source_id=right.source.pk,
        trigger_latest_id=left.latest.pk,
        peer_latest_id=right.latest.pk,
        kind=pair.kind,
        zone=settings.TIME_ZONE,
        previous_id=pair.head_id,
        recorded_by=actor,
        recorder=name_of(actor),
        **values,
    )
    row.audit_event = record_event(
        actor=actor, action=row._meta.label_lower, obj=row, after=_audit(row)
    )
    try:
        row.save(force_insert=True)
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
        if constraint == "cytology_correlation_grant":
            raise PermissionDenied from None
        if constraint == "cytology_correlation_time":
            raise ValidationError(
                "The server clock is behind the recorded work. Try again later.", code="time_order"
            ) from None
        if constraint in ("cytology_correlation_valid", "correlation_review_number"):
            _stale()
        raise
    return row


@sensitive_variables()
@transaction.atomic
def record_review(
    *,
    actor,
    trigger_id,
    peer_id,
    evidence,
    outcome,
    cause="",
    affects_care=None,
    reason="",
    target_id=None,
    category_id=None,
    category_revision=None,
    amendment_reason="",
    reuse_draft=False,
):
    """Bind a decision to the observed head. A care-impact decision includes its draft."""
    if not isinstance(actor, User) or not valid_id(actor.pk):
        raise PermissionDenied
    if not at_read_committed():
        raise ValidationError("Correlation changes require READ COMMITTED isolation.")
    with holding(actor) as current:
        if current is None or not can_correlate(current):
            raise PermissionDenied
        if (
            not valid_id(trigger_id)
            or not valid_id(peer_id)
            or not isinstance(evidence, str)
            or len(evidence) != 64
            or not evidence.isascii()
        ):
            _stale()
        cause = checked_text(cause, "cause", CAUSE_MAX, required=False)
        reason = checked_text(reason, "reason", REASON_MAX, required=False)
        amendment_reason = checked_text(
            amendment_reason, "amendment_reason", AMENDMENT_REASON_MAX, required=False
        )
        _, before = _read(current, trigger_id, peer_id, evidence)
        target = _target(before, outcome, cause, affects_care, target_id)
        category = _opening(target, category_id, category_revision, amendment_reason, reuse_draft)
        _hold(current, before, target, category)
        row, pair = _read(current, trigger_id, peer_id, evidence)
        previous = next(_history(row, head_only=True), None)
        if previous:
            if not reason:
                raise ValidationError({"reason": "Give the reason for this correction."})
            old_peer = previous.target == previous.peer_source if previous.target else None
            same_target = (target == pair.peer if target else None) == old_peer
            if same_target and (outcome, cause, affects_care) == (
                previous.outcome,
                previous.cause,
                previous.affects_care,
            ):
                raise ValidationError("The review is unchanged.", code="unchanged")
        elif reason:
            raise ValidationError({"reason": "Only a correction needs a reason."})
        draft = revision = None
        if target:
            draft, revision = _amend(current, target, category, category_revision, amendment_reason)
        return _append(
            current,
            pair,
            number=previous.number + 1 if previous else 1,
            outcome=outcome,
            cause=cause,
            affects_care=affects_care,
            reason=reason,
            draft=draft,
            amendment_revision_id=revision,
            reuse_draft=reuse_draft,
        )
