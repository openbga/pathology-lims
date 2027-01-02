"""Stop waiting for a replacement of a withdrawn original.

Once any original was recorded a report request can no longer be cancelled or voided, so a send-out
whose only original was withdrawn for good would wait forever. A supervisor ends that wait with a
reason. The record belongs to that one withdrawal and changes nothing else: the request stays open,
another original can still be received, and signed summaries keep their own review.
"""

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from attachments.services import may_withdraw
from core.audit import record_event

from . import dispatch, waiting
from . import dispatch_evidence as evidence
from . import dispatch_selectors as selectors
from .dispatch_models import REASON_MAX
from .models import SourceWithdrawal, WaitStop

ACTION = "referrals.wait_stopped"


def require_stopper(user):
    """The people who may withdraw an original. They need not see the patient: nothing is shown."""
    if user is None or not may_withdraw(user):
        raise PermissionDenied


@sensitive_variables()
@transaction.atomic
def stop_waiting(*, actor, case_id, dispatch_id, token, reason):
    require_stopper(actor)
    current, claim, subject = dispatch._begin(actor, case_id, token, waiting.STOP, dispatch_id)
    reason = dispatch._text("reason", reason, REASON_MAX).strip()
    case = dispatch._lock_case(current, subject)
    request = selectors._request(case, dispatch_id, lock=True)
    require_stopper(current)
    prior = WaitStop.objects.filter(submission_id=claim.pk, actor=current).first()
    if prior:
        # An exact retry returns what it recorded, even if an original arrived since.
        if (
            prior.withdrawal.source.dispatch_id != request.pk
            or prior.reason != reason
            or prior.patient_id != case.patient_id
        ):
            evidence.changed()
        return prior
    withdrawal_id, reading = waiting.stoppable(case, request.pk)
    if withdrawal_id is None or claim.reading != reading:
        evidence.changed()
    withdrawal = SourceWithdrawal.objects.select_related("source").get(pk=withdrawal_id)
    stop = WaitStop.objects.create(
        withdrawal=withdrawal,
        patient_id=case.patient_id,
        actor=current,
        reason=reason,
        submission_id=claim.pk,
    )
    record_event(
        actor=current,
        action=ACTION,
        obj=stop,
        after={
            "case": case.pk,
            "dispatch": request.pk,
            "source": withdrawal.source_id,
            "sequence": withdrawal.source.sequence,
        },
    )
    return stop
