"""Atomic send-outs, reasoned amendments, cancellations and corrections of mistaken sends.

Hold accounts and the submission before patient, register and custody locations. All case
work then serializes on the case, parts, blocks, slides, orders and request, in that order.
A report signature changes the reviewed context but never closes these dedicated actions.
"""

import uuid
from datetime import date
from unicodedata import normalize
from zoneinfo import ZoneInfoNotFoundError

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import F, Max
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actors
from accounts.models import User
from cases.days import laboratory_date, laboratory_zone
from cases.models import Case
from cases.services import lock_case_parts
from core.audit import record_event
from core.concurrency import at_read_committed
from custody import events, material
from custody.evidence import heads
from custody.models import Action, Location, LocationRevision
from custody.permissions import require_handover
from further_work.models import Order
from jobs.locks import share_lock
from patients.models import Patient
from requisitions.status import require_material
from stations.models import Kind

from . import directory
from . import dispatch_evidence as evidence
from . import dispatch_selectors as selectors
from .dispatch_models import CARRIER_MAX, REASON_MAX, TEST_MAX, TRACKING_MAX
from .models import Dispatch, DispatchAction, DispatchLine, DispatchRevision

SUBMISSION_LOCK = 19621
SENT_DATE = "Use a date from case receipt through today."
DETAILS = ("test", "sent_on", "carrier", "tracking_number")


def _begin(actor, case_id, token, action, dispatch_id=None, line_id=None):
    if not at_read_committed():
        raise ValidationError("Send-outs require READ COMMITTED isolation.")
    if not material.valid_id(getattr(actor, "pk", None)):
        raise PermissionDenied
    require_handover(actor, Kind.BLOCK)
    claim = evidence.read(actor, action, case_id, dispatch_id, line_id, token)
    # Voiding a mistaken handover retains the original handler, even after deactivation.
    accounts = {actor.pk}
    if claim.handler_id:
        accounts.add(claim.handler_id)
    current = {u.pk: u for u in hold_actors([User(pk=pk) for pk in accounts])}.get(actor.pk)
    if current is None:
        raise PermissionDenied
    require_handover(current, Kind.BLOCK)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)", [SUBMISSION_LOCK, claim.pk.int % (2**31)]
        )
    try:
        subject = selectors._case(current, case_id)
    except Case.DoesNotExist:
        evidence.changed()
    share_lock(Patient, [subject.patient_id])
    return current, claim, subject


def _lock_case(current, subject):
    lock_case_parts(actor=current, case_id=subject.pk, open_only=False)
    try:
        case = selectors._case(current, subject.pk)
    except Case.DoesNotExist:
        evidence.changed()
    if selectors._context(case) != selectors._context(subject):
        evidence.changed()
    return case


def _text(name, value, limit):
    # A textarea can submit CRLF or LF for the same line break.
    if name in ("test", "reason") and isinstance(value, str):
        value = value.replace("\r\n", "\n").replace("\r", "\n")
    if (
        not isinstance(value, str)
        or not normalize("NFKC", value).strip()
        or "\x00" in value
        or len(value) > limit
    ):
        raise ValidationError({name: f"Give text of up to {limit:,} characters."})
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ValidationError({name: "Give valid text."}) from None
    return value


def _details(test, sent_on, carrier, tracking_number):
    if type(sent_on) is not date:
        raise ValidationError({"sent_on": "Give the date sent."})
    return dict(
        test=_text("test", test, TEST_MAX),
        sent_on=sent_on,
        carrier=_text("carrier", carrier, CARRIER_MAX),
        tracking_number=_text("tracking_number", tracking_number, TRACKING_MAX),
    )


def _append(current, case, request, claim, action, details, *, prior=None, reason=""):
    if action in (DispatchAction.SENT, DispatchAction.CORRECTED):
        try:
            zone = laboratory_zone().key
            valid_day = (
                laboratory_date(case.received_at)
                <= details["sent_on"]
                <= laboratory_date(timezone.now())
            )
        except ValueError, ZoneInfoNotFoundError:
            valid_day = False
        if not valid_day:
            raise ValidationError({"sent_on": SENT_DATE})
    else:
        zone = prior.time_zone
    try:
        entry = DispatchRevision.objects.create(
            dispatch=request,
            sequence=prior.sequence + 1 if prior else 1,
            action=action,
            actor=current,
            patient_id=case.patient_id,
            target_id=case.target_id,
            submission_id=claim.pk,
            reason=reason,
            time_zone=zone,
            **details,
        )
    except IntegrityError as exc:
        # A zone installed for Python may have no exact equivalent on this database.
        if (
            getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
            != "referrals_sent_date"
        ):
            raise
        raise ValidationError({"sent_on": SENT_DATE}) from None
    record_event(
        actor=current,
        action=f"referrals.{action}",
        obj=entry,
        after={
            "case": case.pk,
            "dispatch": request.pk,
            "sequence": entry.sequence,
            "laboratory_revision": request.laboratory_revision_id,
            "items": request.item_count,
        },
    )
    return entry


def _saved(current, subject, claim, action):
    prior = (
        DispatchRevision.objects.select_related("dispatch")
        .filter(
            submission_id=claim.pk,
            actor=current,
            dispatch__case_id=subject.pk,
            action=action,
        )
        .first()
    )
    if prior:
        case = _lock_case(current, subject)
        if prior.patient_id != case.patient_id or prior.target_id != case.target_id:
            evidence.changed()
        for kind in prior.dispatch.lines.values_list("kind", flat=True).distinct():
            require_handover(current, kind)
    return prior


def _available(current, case, claim, keys):
    records = material.items(case, lock=True)
    list(
        Order.objects.filter(case_id=case.pk)
        .order_by("pk")
        .select_for_update()
        .values_list("pk", flat=True)
    )
    _, choices, reading = selectors._inventory(current, case, records)
    if claim.reading != reading:
        evidence.changed()
    if not keys <= {row.key for row in choices if not row.unavailable}:
        raise ValidationError({"items": "Choose only available blocks and slides on this case."})
    selected = [r for r in records if selectors._key(r.item) in keys]
    for kind in {r.item.kind for r in selected}:
        require_handover(current, kind)
    # As for other custody, a requisition hold affects grossing. Rejection ends handling.
    require_material(case.pk, {r.part_id for r in selected})
    return selected


@sensitive_variables()
@transaction.atomic
def send(
    *, actor, case_id, token, laboratory_revision_id, items, test, sent_on, carrier, tracking_number
):
    current, claim, subject = _begin(actor, case_id, token, DispatchAction.SENT)
    if not material.valid_id(laboratory_revision_id):
        raise ValidationError({"laboratory_revision_id": "Choose a referral laboratory."})
    if (
        not isinstance(items, (tuple, list))
        or not items
        or not all(isinstance(key, str) for key in items)
        or len(set(items)) != len(items)
    ):
        raise ValidationError({"items": "Choose one or more different blocks or slides."})
    keys = set(items)
    details = _details(test, sent_on, carrier, tracking_number)
    saved = _saved(current, subject, claim, DispatchAction.SENT)
    if saved:
        roster = saved.dispatch.lines.values_list("kind", "item_id")
        if (
            saved.dispatch.laboratory_revision_id != laboratory_revision_id
            or keys != {f"{kind}:{pk}" for kind, pk in roster}
            or any(getattr(saved, name) != value for name, value in details.items())
        ):
            evidence.changed()
        return saved.dispatch

    places = heads(case_id).values_list("kind", "item_id", "destination__location_id")
    origins = [place for kind, pk, place in places if f"{kind}:{pk}" in keys]
    (lab,) = directory.hold_revisions(current, [laboratory_revision_id], location_ids=origins)
    case = _lock_case(current, subject)
    selected = _available(current, case, claim, keys)
    latest = Dispatch.objects.filter(case_id=case.pk).aggregate(last=Max("sequence"))["last"]
    request = Dispatch.objects.create(
        case_id=case.pk,
        sequence=(latest or 0) + 1,
        laboratory_revision=lab,
        item_count=len(selected),
    )
    _append(current, case, request, claim, DispatchAction.SENT, details)
    lines = []
    for record in selected:
        item = record.item
        sent = events.append(
            actor=current,
            case_id=case.pk,
            kind=item.kind,
            item_id=item.pk,
            seen=events.position(case.pk, item.kind, item.pk),
            action=Action.SENT,
            destination_id=lab.location_revision_id,
            handler_id=current.pk,
            relinquished_by_id=current.pk,
            submission_id=uuid.uuid4(),
        )
        lines.append(
            DispatchLine(
                dispatch=request, part_id=record.part_id, kind=item.kind, item_id=item.pk, sent=sent
            )
        )
    # Check the roster once for the whole list, with each linked handover already recorded.
    DispatchLine.objects.bulk_create(lines)
    return request


def _restore(current, case, lines, reason):
    require_material(case.pk, {line.part_id for line in lines})
    prior = [line.sent.source.location_id for line in lines if line.sent.source_id]
    places = dict(
        LocationRevision.objects.filter(
            location_id__in=prior, is_active=True, revision=F("location__revision")
        ).values_list("location_id", "pk")
    )
    for line in lines:
        seen = events.position(case.pk, line.kind, line.item_id)
        if seen.previous_id != line.sent_id:
            evidence.changed()
        source = line.sent.source
        events.append(
            actor=current,
            case_id=case.pk,
            kind=line.kind,
            item_id=line.item_id,
            seen=seen,
            action=Action.CORRECTED,
            destination_id=places.get(source.location_id) if source else None,
            handler_id=seen.handler_id,
            submission_id=uuid.uuid4(),
            reason=reason,
        )


@sensitive_variables()
@transaction.atomic
def _revise(actor, case_id, dispatch_id, token, reason, action, proposed=None):
    current, claim, subject = _begin(actor, case_id, token, action, dispatch_id)
    reason = _text("reason", reason, REASON_MAX).strip()
    changes = _details(*proposed) if proposed else None
    saved = _saved(current, subject, claim, action)
    if saved:
        if (
            saved.dispatch_id != dispatch_id
            or saved.reason != reason
            or (changes and any(getattr(saved, k) != v for k, v in changes.items()))
        ):
            evidence.changed()
        return saved

    if action == DispatchAction.VOIDED:
        endpoints = DispatchLine.objects.filter(
            dispatch_id=dispatch_id, dispatch__case_id=case_id
        ).values_list("sent__source__location_id", "sent__destination__location_id")
        share_lock(Location, [pk for pair in endpoints for pk in pair])
    case = _lock_case(current, subject)
    if action == DispatchAction.VOIDED:
        records = {(r.item.kind, r.item.pk): r for r in material.items(case, lock=True)}
    request = selectors._request(case, dispatch_id, lock=True)
    lines = list(selectors._lines(request))
    for kind in {line.kind for line in lines}:
        require_handover(current, kind)
    prior = request.revisions.order_by("-sequence").first()
    out = set(selectors.outstanding().filter(dispatch=request).values_list("pk", flat=True))
    review = selectors._change_reading(case, request, prior, lines, out)
    if action == DispatchAction.VOIDED:
        review = selectors._void_reading(review, lines, records)
    if (
        prior.action in (DispatchAction.VOIDED, DispatchAction.CANCELLED)
        or claim.reading != review
        or (action != DispatchAction.CORRECTED and request.has_source)
        or (action == DispatchAction.VOIDED and len(out) != len(lines))
    ):
        evidence.changed()
    previous = {name: getattr(prior, name) for name in DETAILS}
    if changes == previous:
        raise ValidationError("Change at least one detail before saving a correction.")
    revision = _append(
        current, case, request, claim, action, changes or previous, prior=prior, reason=reason
    )
    if action == DispatchAction.VOIDED:
        _restore(current, case, lines, reason)
    return revision


def correct(*, actor, case_id, dispatch_id, token, test, sent_on, carrier, tracking_number, reason):
    return _revise(
        actor,
        case_id,
        dispatch_id,
        token,
        reason,
        DispatchAction.CORRECTED,
        (test, sent_on, carrier, tracking_number),
    )


def cancel(*, actor, case_id, dispatch_id, token, reason):
    """End the reporting request. Material still needs its own recorded return."""
    return _revise(actor, case_id, dispatch_id, token, reason, DispatchAction.CANCELLED)


def void(*, actor, case_id, dispatch_id, token, reason):
    """Correct a mistaken send and every linked handling entry in one transaction."""
    return _revise(actor, case_id, dispatch_id, token, reason, DispatchAction.VOIDED)
