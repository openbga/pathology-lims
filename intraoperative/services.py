"""Record an already completed administrative step under the ordinary case locks."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.debug import sensitive_variables

from cases.selectors import readable_cases
from cases.services import lock_case_parts
from catalog.models import CaseType
from core.audit import record_event
from core.signoffs import name_of
from jobs.locks import share_lock
from reports import calls, delivery
from reports.call_models import CallEntry
from reports.call_selectors import require_logger
from reports.content import iso_instant
from reports.rules import checked_text
from signout.permissions import can_take

from . import selectors
from .models import (
    PRELIMINARY_LIMIT,
    REASON_LIMIT,
    Correlation,
    Entry,
    Kind,
    Material,
    Outcome,
    Receipt,
    Result,
)
from .permissions import reader

WRONG_CALL = "Choose an effective conversation with a clinician on this case after receipt."
WRONG_MATERIAL = "Choose eligible material on this part for the recorded consultation type."


def _changed():
    raise ValidationError(selectors.STALE, code="changed")


def _person(user, case_id, entry_id, received_by_id, call_id):
    """Read immutable references to take the account and directory locks in order.

    Preserving a previously verified identity does not require someone who has
    left the laboratory to be made active. The locked reading checks it again.
    """
    entries = Entry.objects.filter(case_id=case_id, case_id__in=readable_cases(user), pk=entry_id)
    if call_id is not None:
        if Result.objects.filter(entry__in=entries, replacement=None, call_id=call_id).exists():
            return None, None
        parties = (
            CallEntry.objects.filter(
                case_id=case_id,
                case_id__in=readable_cases(user),
                pk=call_id,
                affiliation__isnull=False,
            )
            .values_list("speaker_id", "affiliation_id")
            .first()
        )
        if not parties:
            raise ValidationError({"call_id": WRONG_CALL})
        return parties
    if (
        received_by_id is not None
        and entry_id is not None
        and Receipt.objects.filter(
            entry__in=entries, replacement=None, received_by_id=received_by_id
        ).exists()
    ):
        return None, None
    return received_by_id, None


@contextmanager
@sensitive_variables()
def _write(actor, case_id, action, seen, entry_id=None, *, receiver=None, call_id=None):
    from reports.services import _hold_tree

    user = reader(actor)
    require_logger(user)
    delivery._id(case_id, "case_id")
    if action != "receive":
        delivery._id(entry_id, "entry_id")
    if action in ("receive", "correct"):
        delivery._id(receiver, "received_by_id")
    if action == "result":
        if not can_take(user):
            raise PermissionDenied
        delivery._id(call_id, "call_id")
    person, affiliation = _person(user, case_id, entry_id, receiver, call_id)
    with delivery._held_people(
        user,
        person,
        authorize=require_logger,
        field="call_id" if call_id else "received_by_id",
        stale=selectors.STALE,
    ) as (current, participant):
        if call_id and person and not can_take(participant):
            raise ValidationError({"call_id": WRONG_CALL})
        type_id = readable_cases(current).values_list("case_type_id", flat=True).get(pk=case_id)
        share_lock(CaseType, [type_id])
        route = calls._hold_order(current, case_id, None, affiliation)
        locked, _ = lock_case_parts(actor=current, case_id=case_id)
        with connection.cursor() as cursor:
            cursor.execute("SELECT reports_consultation_lock(%s)", [case_id])
        _hold_tree(locked)
        reviewed = selectors.review(current, case_id, action, entry_id)
        case = reviewed.case
        if (
            route != (case["patient_id"], case["client_id"], case["site_id"])
            or not isinstance(seen, str)
            or len(seen) != 64
            or not seen.isascii()
            or not constant_time_compare(seen, reviewed.seen)
        ):
            _changed()
        yield current, participant, reviewed


def _revision(user, case, prior, reason):
    if prior:
        reason = checked_text(reason, "reason", REASON_LIMIT)
    elif reason != "":
        raise ValidationError({"reason": "Give a reason only when changing an entry."})
    return {
        "assignment_id": case["assignment_id"],
        "revision": prior["revision"] + 1 if prior else 1,
        "supersedes_id": prior["pk"] if prior else None,
        "recorded_by": user,
        "recorded_by_name": name_of(user),
        "reason": reason,
    }


@sensitive_variables()
def _audit(user, row, action, **facts):
    record_event(
        actor=user,
        action=f"intraoperative.{action}",
        obj=row,
        after={
            "entry": row.entry_id,
            "revision": row.revision,
            "supersedes": row.supersedes_id,
            **facts,
        },
        reason=row.reason,
    )
    return row


def _time(value, case, entry):
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise ValidationError({"received_at": "Give a receipt date and time."})
    try:
        actual = value.astimezone(UTC)
        if actual.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
            raise ValueError
    except ValueError, OverflowError:
        raise ValidationError({"received_at": "Give a valid receipt date and time."}) from None
    start, end = case["received_at"], delivery._now()
    if entry:
        original = entry["receipts"][0]
        start = max(start, original["case_received_at"])
        end = min(end, original["recorded_at"])
        # A receipt editor need not have draft or call-log access.
        if Result.objects.filter(
            entry_id=entry["pk"],
            replacement=None,
            call__replacement=None,
            call__occurred_at__lt=actual,
        ).exists():
            raise ValidationError({"received_at": "Receipt must not follow the recorded report."})
    if not start <= actual <= end:
        raise ValidationError(
            {
                "received_at": "Choose a time from case receipt through the initial recording."
                if entry
                else "Choose a time from case receipt through now."
            }
        )
    return actual


def _receipt(
    user,
    review,
    *,
    kind,
    received_at,
    received_by_id,
    received_by_name,
    reason,
    part_id=None,
    voided=False,
):
    case = review.case
    entry = review.entry
    prior = entry["receipt"] if entry else None
    if not isinstance(kind, str) or kind not in Kind.values:
        raise ValidationError({"kind": "Choose a consultation type."})
    if not voided:
        received_at = _time(received_at, case, entry)
        if prior and received_by_id == prior["received_by_id"]:
            received_by_name = prior["received_by_name"]
            if kind == prior["kind"] and received_at == prior["received_at"]:
                raise ValidationError("Change a receiving detail before recording a correction.")
    if entry:
        entry_id = entry["pk"]
    else:
        delivery._id(part_id, "part_id")
        if part_id not in {part["pk"] for part in review.parts}:
            raise ValidationError({"part_id": "Choose an available part of this case."})
        entry_id = Entry.objects.create(
            case_id=case["pk"],
            part_id=part_id,
            number=Entry.objects.filter(case_id=case["pk"]).count() + 1,
        ).pk
    row = Receipt.objects.create(
        entry_id=entry_id,
        kind=kind,
        received_at=received_at,
        received_by_id=received_by_id,
        received_by_name=received_by_name,
        case_received_at=case["received_at"],
        voided=voided,
        patient_id=case["patient_id"],
        client_id=case["client_id"],
        site_id=case["site_id"],
        boundary_id=case["boundary_id"],
        **_revision(user, case, prior, reason),
    )
    action = "voided" if voided else "corrected" if prior else "received"
    return _audit(
        user,
        row,
        action,
        kind=kind,
        received_by=received_by_id,
        received_at=iso_instant(received_at),
    )


@sensitive_variables()
@transaction.atomic
def receive(*, actor, case_id, seen, part_id, kind, received_at, received_by_id):
    with _write(actor, case_id, "receive", seen, receiver=received_by_id) as (user, person, review):
        return _receipt(
            user,
            review,
            part_id=part_id,
            kind=kind,
            received_at=received_at,
            received_by_id=person.pk,
            received_by_name=name_of(person),
            reason="",
        )


@sensitive_variables()
@transaction.atomic
def correct(*, actor, case_id, seen, entry_id, kind, received_at, received_by_id, reason):
    with _write(actor, case_id, "correct", seen, entry_id, receiver=received_by_id) as (
        user,
        person,
        review,
    ):
        return _receipt(
            user,
            review,
            kind=kind,
            received_at=received_at,
            received_by_id=received_by_id,
            received_by_name=name_of(person),
            reason=reason,
        )


@sensitive_variables()
@transaction.atomic
def void(*, actor, case_id, seen, entry_id, reason):
    with _write(actor, case_id, "void", seen, entry_id) as (user, _, review):
        prior = review.entry["receipt"]
        return _receipt(
            user,
            review,
            kind=prior["kind"],
            received_at=prior["received_at"],
            received_by_id=prior["received_by_id"],
            received_by_name=prior["received_by_name"],
            reason=reason,
            voided=True,
        )


def _selection(values, choices, field):
    if not isinstance(values, (list, tuple)):
        raise ValidationError({field: WRONG_MATERIAL})
    chosen = {delivery._id(value, field) for value in values}
    if len(chosen) != len(values) or not chosen.issubset({item["pk"] for item in choices}):
        raise ValidationError({field: WRONG_MATERIAL})
    return sorted(chosen)


def _material(review, block_ids, slide_ids, deferred):
    if type(deferred) is not bool:
        raise ValidationError({"deferred": "Choose whether this consultation was deferred."})
    blocks = _selection(block_ids, review.blocks, "block_ids")
    slides = _selection(slide_ids, review.slides, "slide_ids")
    kind = review.entry["receipt"]["kind"]
    if not deferred and kind != Kind.GROSS and not slides:
        raise ValidationError({"slide_ids": WRONG_MATERIAL})
    if kind == Kind.FROZEN and set(blocks) != {
        s["block_id"] for s in review.slides if s["pk"] in slides
    }:
        raise ValidationError({"block_ids": "Select each block with its own slides."})
    return blocks, slides


def _same_material(prior, blocks, slides):
    return blocks == sorted(m["block_id"] for m in prior["materials"] if m["block_id"]) and (
        slides == sorted(m["slide_id"] for m in prior["materials"] if m["slide_id"])
    )


def unavailable_material(review):
    """Prior links the current picker cannot offer, keyed by kind and id."""
    prior = review.entry["result"]
    if not prior:
        return {}
    available = {
        "block": {item["pk"] for item in review.blocks},
        "slide": {item["pk"] for item in review.slides},
    }
    missing = {}
    for link in prior["materials"]:
        kind = "block" if link["block_id"] else "slide"
        pk = link[f"{kind}_id"]
        if pk not in available[kind]:
            missing[f"{kind}:{pk}"] = link
    return missing


@sensitive_variables()
@transaction.atomic
def record_result(
    *,
    actor,
    case_id,
    seen,
    entry_id,
    preliminary,
    call_id,
    block_ids=(),
    slide_ids=(),
    remove_unavailable=(),
    deferred=False,
    reason="",
):
    with _write(actor, case_id, "result", seen, entry_id, call_id=call_id) as (user, _, review):
        if call_id not in {call["pk"] for call in review.calls}:
            raise ValidationError({"call_id": WRONG_CALL})
        preliminary = checked_text(preliminary, "preliminary", PRELIMINARY_LIMIT)
        blocks, slides = _material(review, block_ids, slide_ids, deferred)
        entry = review.entry
        receipt_id = entry["receipt"]["pk"]
        prior = entry["result"]
        if prior:
            same = _same_material(prior, blocks, slides)
            if not same and entry["rejected"]:
                raise ValidationError("Keep the reported material on a rejected part.")
            if same and (receipt_id, preliminary, call_id, deferred) == (
                prior["receipt_id"],
                prior["preliminary"],
                prior["call_id"],
                prior["deferred"],
            ):
                raise ValidationError("Change a reported fact before recording a correction.")
        if remove_unavailable != tuple(unavailable_material(review)):
            raise ValidationError(
                {"remove_unavailable": "Confirm the exact unavailable links to remove."}
            )
        row = Result.objects.create(
            entry_id=entry_id,
            receipt_id=receipt_id,
            call_id=call_id,
            preliminary=preliminary,
            deferred=deferred,
            material_count=len(blocks) + len(slides),
            **_revision(user, review.case, prior, reason),
        )
        Material.objects.bulk_create(
            [Material(result=row, block_id=pk) for pk in blocks]
            + [Material(result=row, slide_id=pk) for pk in slides]
        )
        return _audit(
            user,
            row,
            "report_corrected" if prior else "reported",
            receipt=receipt_id,
            call=call_id,
            preliminary=preliminary,
            deferred=deferred,
            blocks=blocks,
            slides=slides,
        )


@sensitive_variables()
@transaction.atomic
def correlate(*, actor, case_id, seen, entry_id, outcome, reason=""):
    with _write(actor, case_id, "correlate", seen, entry_id) as (user, _, review):
        if not isinstance(outcome, str) or outcome not in Outcome.values:
            raise ValidationError({"outcome": "Choose a correlation outcome."})
        if not review.diagnosis and outcome != Outcome.DEFERRED:
            raise ValidationError({"outcome": "Only Deferred is available for a rejected part."})
        entry = review.entry
        prior = entry["correlation"]
        if prior and entry["current"] and prior["outcome"] == outcome:
            raise ValidationError("Change the outcome before replacing a current correlation.")
        with connection.cursor() as cursor:
            cursor.execute("SELECT intraoperative_evidence(%s)::text", [entry_id])
            evidence = cursor.fetchone()[0]
        if evidence is None:
            _changed()
        row = Correlation.objects.create(
            entry_id=entry_id,
            receipt_id=entry["receipt"]["pk"],
            result_id=entry["result"]["pk"],
            diagnosis_revision_id=review.diagnosis and review.diagnosis["pk"],
            outcome=outcome,
            recorded_by_has_name=bool(user.get_full_name()),
            evidence=json.loads(evidence),
            **_revision(user, review.case, prior, reason),
        )
        return _audit(
            user,
            row,
            "correlation_corrected" if prior else "correlated",
            receipt=row.receipt_id,
            result=row.result_id,
            diagnosis_revision=row.diagnosis_revision_id,
            outcome=outcome,
        )
