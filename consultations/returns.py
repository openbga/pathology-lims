"""Atomic returns to a referring organization, corrections and voids.

Follow the case lock order. A return owns the case even when it is closed, but
never reopens ordinary work. The actual outgoing handling always uses the
database clock and the operator's own account.
"""

import uuid
from contextlib import contextmanager
from datetime import date
from unicodedata import category, normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts.acting import hold_actors
from accounts.models import User
from accounts.roles import require_role
from cases.days import laboratory_zone
from cases.models import Case
from cases.permissions import require_accessioner
from cases.services import lock_case_parts
from clients.models import Client, ClientSite
from core.audit import record_event
from core.concurrency import at_read_committed
from custody import events, material
from custody.evidence import heads
from custody.models import Action, Location, LocationKind, LocationRevision
from custody.permissions import require_handover
from further_work.models import Order
from jobs.locks import is_lock_unavailable, share_lock
from patients.models import Patient

from . import return_evidence as evidence
from . import return_selectors as selectors
from .models import ReceiptKind, ReceiptLine, ReturnAction, ReturnBatch, ReturnLine, ReturnRevision
from .return_models import CARRIER_MAX, REASON_MAX

SUBMISSION_LOCK = 19630
DATE_ERROR = (
    "Choose a date from the last recorded handling through the day the return was recorded."
)
AUDIT = {
    ReturnAction.RETURNED: "consultation.returned",
    ReturnAction.CORRECTED: "consultation.return_corrected",
    ReturnAction.VOIDED: "consultation.return_voided",
}


def _begin(actor, case_id, token, action, batch_id=None):
    if not at_read_committed():
        raise ValidationError("Returns require READ COMMITTED isolation.")
    if not material.valid_id(getattr(actor, "pk", None)):
        raise PermissionDenied
    require_accessioner(actor)
    claim = evidence.read(actor, action, case_id, token, batch_id=batch_id)
    ids = {actor.pk}
    if claim.handler_id:
        ids.add(claim.handler_id)
    current = {u.pk: u for u in hold_actors([User(pk=pk) for pk in ids])}.get(actor.pk)
    if current is None:
        raise PermissionDenied
    # The return triggers need the writer FOR SHARE NOWAIT. A separate
    # original handler on a void keeps the ordinary account lock.
    share_lock(User, [current.pk])
    require_accessioner(current)
    if action == ReturnAction.VOIDED:
        require_role(current, "supervisor")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            [SUBMISSION_LOCK, claim.submission.int % (2**31)],
        )
    try:
        subject = selectors._case(current, case_id)
    except Case.DoesNotExist:
        evidence.changed()
    share_lock(Patient, [subject.patient_id])
    return current, claim, subject


def _lock_case(user, subject):
    lock_case_parts(actor=user, case_id=subject.pk, open_only=False)
    case = selectors._case(user, subject.pk)
    if selectors._context(case) != selectors._context(subject):
        evidence.changed()
    return case


def _locked_inventory(user, subject, *, location_revision_id=None, batch_id=None):
    # The immutable batch can name an earlier site. Review both directory
    # entries and the current revision of each original custody endpoint.
    sites = [subject.site_id]
    locations = list(heads(subject.pk).values_list("destination__location_id", flat=True))
    if batch_id is not None:
        rows = ReturnLine.objects.filter(
            batch_id=batch_id, batch__source__consultation_id=subject.pk
        ).values_list(
            "batch__source__site_id", "sent__source__location_id", "sent__destination__location_id"
        )
        for site, origin, destination in rows:
            sites.append(site)
            locations.extend((origin, destination))
    else:
        locations.extend(
            LocationRevision.objects.filter(pk=location_revision_id).values_list(
                "location_id", flat=True
            )
        )
    share_lock(Client, [subject.client_id])
    share_lock(ClientSite, sites)
    share_lock(Location, locations)
    case = _lock_case(user, subject)
    records = material.items(case, lock=True)
    for model, scope in (
        (Order, {"case_id": case.pk}),
        (ReceiptLine, {"consultation_id": case.pk}),
    ):
        list(
            model.objects.filter(**scope)
            .order_by("pk")
            .select_for_update()
            .values_list("pk", flat=True)
        )
    return case, selectors._inventory(user, case, records)


def _saved(user, subject, claim, action):
    saved = (
        ReturnRevision.objects.select_related("batch")
        .filter(
            submission_id=claim.submission,
            batch__source__consultation_id=subject.pk,
            actor=user,
            action=action,
        )
        .first()
    )
    if saved:
        case = _lock_case(user, subject)
        if saved.patient_id != case.patient_id:
            evidence.changed()
        for kind in saved.batch.lines.values_list("receipt__kind", flat=True).distinct():
            require_handover(user, "part" if kind == ReceiptKind.TISSUE else kind)
    return saved


def _text(name, value, limit):
    if isinstance(value, str) and name == "reason":
        value = value.replace("\r\n", "\n").replace("\r", "\n")
    if (
        not isinstance(value, str)
        or len(value) > limit
        or not normalize("NFKC", value).strip()
        or any(
            category(c) in ("Cc", "Cs") and not (name == "reason" and c in "\n\t") for c in value
        )
    ):
        raise ValidationError({name: f"Give text of up to {limit:,} characters."})
    return value.strip()


def _details(returned_on, carrier):
    if type(returned_on) is not date:
        raise ValidationError({"returned_on": "Choose the return date."})
    return returned_on, _text("carrier", carrier, CARRIER_MAX)


def _date(returned_on, earliest, latest, time_zone=None):
    try:
        zone = ZoneInfo(time_zone) if time_zone else laboratory_zone()
        valid = (
            timezone.localtime(earliest, zone).date()
            <= returned_on
            <= timezone.localtime(latest, zone).date()
        )
    except ValueError, ZoneInfoNotFoundError:
        valid = False
    if not valid:
        raise ValidationError({"returned_on": DATE_ERROR})
    return zone.key


@contextmanager
def _return_errors():
    """Translate known refusals after the entire write has rolled back."""
    try:
        yield
    except OperationalError as exc:
        # A role edit can hold the group while waiting for an account gate.
        # Keep the triggers' NOWAIT checks, including for memberships added
        # between the return revision and its lines.
        if not is_lock_unavailable(exc):
            raise
        raise ValidationError(
            "Another change is in progress. Nothing was saved. Try again in a moment.",
            code="busy",
        ) from None
    except IntegrityError as exc:
        # PostgreSQL can see a different day or lack the application's zone.
        details = getattr(exc.__cause__, "diag", None)
        if getattr(details, "constraint_name", None) != "consultations_return_date":
            raise
        raise ValidationError({"returned_on": DATE_ERROR}) from None


def _append(user, case, batch, claim, action, details, zone, *, prior=None, reason=""):
    returned_on, carrier = details
    revision = ReturnRevision.objects.create(
        batch=batch,
        sequence=prior.sequence + 1 if prior else 1,
        action=action,
        actor=user,
        patient_id=case.patient_id,
        submission_id=claim.submission,
        returned_on=returned_on,
        time_zone=zone,
        carrier=carrier,
        reason=reason,
    )
    record_event(
        actor=user,
        action=AUDIT[action],
        obj=revision,
        after={
            "case": case.pk,
            "batch": batch.pk,
            "sequence": revision.sequence,
            "source": batch.source_id,
            "client": batch.confirmed_client_id,
            "location_revision": batch.location_revision_id,
            "items": batch.item_count,
        },
    )
    return revision


@sensitive_variables()
@_return_errors()
@transaction.atomic
def record(
    *, actor, case_id, token, line_ids, location_revision_id, confirmed, returned_on, carrier
):
    user, claim, subject = _begin(actor, case_id, token, ReturnAction.RETURNED)
    keys = evidence.selected(line_ids, location_revision_id)
    if confirmed is not True:
        raise ValidationError(
            {"confirmed": "Confirm this location is for the referring laboratory."}
        )
    details = _details(returned_on, carrier)
    saved = _saved(user, subject, claim, ReturnAction.RETURNED)
    if saved:
        if (
            details != (saved.returned_on, saved.carrier)
            or saved.batch.location_revision_id != location_revision_id
            or keys != sorted(saved.batch.lines.values_list("receipt_id", flat=True))
        ):
            evidence.changed()
        return saved.batch

    case, stock = _locked_inventory(user, subject, location_revision_id=location_revision_id)
    if claim.reading != evidence.digest(stock.reading, keys, location_revision_id):
        evidence.changed()
    items, destination = selectors._selection(user, stock, keys, location_revision_id)
    earliest = max(stock.latest[i.kind, i.item_id].handled_at for i in items)
    zone = _date(returned_on, max(earliest, case.received_at), timezone.now())
    batch = ReturnBatch.objects.create(
        source_id=case.source_id,
        confirmed_client_id=case.client_id,
        location_revision=destination,
        item_count=len(items),
    )
    _append(user, case, batch, claim, ReturnAction.RETURNED, details, zone)
    lines = []
    for item in items:
        seen = events.position(case.pk, item.kind, item.item_id)
        if seen.previous_id != stock.latest[item.kind, item.item_id].pk:
            evidence.changed()
        sent = events.append(
            actor=user,
            case_id=case.pk,
            kind=item.kind,
            item_id=item.item_id,
            action=Action.SENT,
            seen=seen,
            destination_id=destination.pk,
            handler_id=user.pk,
            relinquished_by_id=user.pk,
            submission_id=uuid.uuid4(),
        )
        lines.append(
            ReturnLine(
                batch=batch,
                receipt_id=item.pk,
                receipt_revision_id=stock.receipts[item.pk].revision_id,
                sent=sent,
            )
        )
    ReturnLine.objects.bulk_create(lines)
    return batch


def _restore(user, case, lines, reason):
    places = dict(
        LocationRevision.objects.filter(
            location_id__in=[line.sent.source.location_id for line in lines],
            is_active=True,
            revision=F("location__revision"),
        )
        .exclude(kind=LocationKind.EXTERNAL)
        .values_list("location_id", "pk")
    )
    for line in lines:
        sent = line.sent
        seen = events.position(case.pk, sent.kind, sent.item_id)
        place = places.get(sent.source.location_id)
        if not place or seen.previous_id != sent.pk:
            evidence.changed()
        events.append(
            actor=user,
            case_id=case.pk,
            kind=sent.kind,
            item_id=sent.item_id,
            action=Action.CORRECTED,
            seen=seen,
            destination_id=place,
            handler_id=seen.handler_id,
            submission_id=uuid.uuid4(),
            reason=reason,
        )


@sensitive_variables()
@_return_errors()
@transaction.atomic
def _revise(actor, case_id, batch_id, token, reason, action, proposed=None):
    user, claim, subject = _begin(actor, case_id, token, action, batch_id)
    why = _text("reason", reason, REASON_MAX)
    details = _details(*proposed) if proposed else None
    saved = _saved(user, subject, claim, action)
    if saved:
        if (
            saved.batch_id != batch_id
            or saved.reason != why
            or (details and details != (saved.returned_on, saved.carrier))
        ):
            evidence.changed()
        return saved

    case, stock = _locked_inventory(user, subject, batch_id=batch_id)
    batch = selectors._batches(case).select_for_update(of=("self",)).get(pk=batch_id)
    lines = tuple(batch.lines.all())
    for kind in {line.sent.kind for line in lines}:
        require_handover(user, kind)
    history = tuple(batch.revisions.all())
    first, prior = history[0], history[-1]
    if (
        prior.action == ReturnAction.VOIDED
        or not selectors._unchanged(stock, lines)
        or claim.reading != selectors._change_reading(stock, batch, prior, lines)
    ):
        evidence.changed()
    previous = prior.returned_on, prior.carrier
    if details == previous:
        raise ValidationError("Change the date or carrier before saving a correction.")
    if details:
        earliest = max(line.sent.previous.handled_at for line in lines)
        _date(details[0], max(earliest, case.received_at), first.recorded_at, first.time_zone)
    revision = _append(
        user,
        case,
        batch,
        claim,
        action,
        details or previous,
        first.time_zone,
        prior=prior,
        reason=why,
    )
    if action == ReturnAction.VOIDED:
        _restore(user, case, lines, why)
    return revision


def correct(*, actor, case_id, batch_id, token, returned_on, carrier, reason):
    return _revise(
        actor, case_id, batch_id, token, reason, ReturnAction.CORRECTED, (returned_on, carrier)
    )


def void(*, actor, case_id, batch_id, token, reason):
    return _revise(actor, case_id, batch_id, token, reason, ReturnAction.VOIDED)
