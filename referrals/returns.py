"""One exact case-local match per item. A mismatch never resolves the submitted input."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from core.audit import record_event
from custody import events, material
from custody.models import Action, Location, LocationRevision
from custody.permissions import require_handover
from jobs.locks import share_lock
from requisitions.status import require_material

from . import dispatch
from . import dispatch_evidence as evidence
from . import dispatch_selectors as selectors
from .models import DispatchLine, ReturnAttempt, ReturnOutcome


@sensitive_variables()
@transaction.atomic
def scan(*, actor, case_id, dispatch_id, line_id, token, identifier, location_revision_id):
    current, claim, subject = dispatch._begin(actor, case_id, token, "return", dispatch_id, line_id)
    if not isinstance(identifier, str):
        raise ValidationError({"identifier": "Scan the full identifier."})
    if not material.valid_id(location_revision_id):
        raise ValidationError({"location_revision_id": "Choose an internal location."})
    selected = DispatchLine.objects.filter(
        pk=line_id, dispatch_id=dispatch_id, dispatch__case_id=case_id
    ).select_related("sent__destination")
    line = selected.first()
    if not line:
        evidence.changed()
    require_handover(current, line.kind)
    destination = (
        LocationRevision.objects.filter(pk=location_revision_id)
        .values_list("location_id", flat=True)
        .first()
    )
    share_lock(Location, [line.sent.destination.location_id, destination])
    case = dispatch._lock_case(current, subject)
    record = material.one_item(case, line.kind, line.item_id, lock=True)
    request = selectors._request(case, dispatch_id, lock=True)
    require_handover(current, line.kind)
    matched = identifier == record.item.identifier
    outcome = ReturnOutcome.MATCHED if matched else ReturnOutcome.MISMATCH
    digest = evidence.review_digest(
        current, claim.pk, line.pk, location_revision_id, record.item.identifier if matched else ""
    )
    saved = ReturnAttempt.objects.filter(submission_id=claim.pk, actor=current, line=line).first()
    if saved:
        if (
            saved.review_digest != digest
            or saved.outcome != outcome
            or saved.patient_id != case.patient_id
            or saved.target_id != case.target_id
        ):
            evidence.changed()
        return saved

    require_material(case_id, [record.part_id])
    latest = request.revisions.order_by("-sequence").first()
    places = selectors._locations()
    seen = events.position(case_id, line.kind, line.item_id)
    if (
        record.status
        or record.part_id != line.part_id
        or seen.previous_id != line.sent_id
        or location_revision_id not in {place.pk for place in places}
        or not selectors.outstanding().filter(pk=line.pk).exists()
        or claim.reading != selectors._return_reading(case, latest, line, record, places)
    ):
        evidence.changed()
    returned = None
    if matched:
        returned = events.append(
            actor=current,
            case_id=case.pk,
            kind=line.kind,
            item_id=line.item_id,
            seen=seen,
            action=Action.RETURNED,
            destination_id=location_revision_id,
            handler_id=current.pk,
            received_by_id=current.pk,
            submission_id=claim.pk,
        )
    attempt = ReturnAttempt.objects.create(
        line=line,
        outcome=outcome,
        returned=returned,
        actor=current,
        patient_id=case.patient_id,
        target_id=case.target_id,
        submission_id=claim.pk,
        review_digest=digest,
    )
    record_event(
        actor=current,
        action=f"referrals.{outcome}",
        obj=attempt,
        after={
            "case": case.pk,
            "dispatch": request.pk,
            "line": line.pk,
            "returned": attempt.returned_id,
        },
    )
    return attempt
