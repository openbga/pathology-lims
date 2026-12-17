"""Two synthetic call logs for the sealed demonstration, using existing assignments."""

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.seed import demo_cases
from core import demo
from core.models import Lab
from signout.models import Assignment

from . import calls
from .call_models import CallMethod
from .call_selectors import available_affiliations, call_review

OUTSTANDING = "DEMO-REQ-014"
ANSWERED = "DEMO-REQ-013"


def seed_call_logs(ctx):
    lab = Lab.objects.filter(pk=1).first()
    if lab is None or not demo.is_sealed(lab):
        return
    actor = User.objects.filter(username="demo_pathologist", is_active=True).first()
    if actor is None:
        return
    for key, case in demo_cases((OUTSTANDING, ANSWERED)).items():
        if case.cancelled_at or case.revision != 1 or case.diagnoses.exists():
            continue
        assignment_id = (
            Assignment.objects.filter(
                case=case,
                pathologist=actor,
                assigned_by__username="demo_pathologists_assistant",
                sequence=1,
                replaced_by__isnull=True,
            )
            .values_list("pk", flat=True)
            .first()
        )
        if assignment_id is None:
            continue
        try:
            with transaction.atomic():
                _seed_case(actor, case, assignment_id=assignment_id, answered=key == ANSWERED)
        except ObjectDoesNotExist, PermissionDenied, ValidationError:
            if ctx.stdout:
                ctx.stdout.write(f"Skipped the demonstration call log for {key}.")


def _seed_case(actor, case, *, assignment_id, answered):
    review = call_review(actor, case.pk, "raise")
    if (
        review.case["latest_issue_id"]
        or review.case["revision"] != case.revision
        or review.case["assignment_id"] != assignment_id
        or review.next_sequence != 1
    ):
        return
    link = available_affiliations(actor, case.pk).get(
        clinician_id=case.ordering_clinician_id, site_id=case.site_id
    )
    finding = calls.raise_finding(
        actor=actor,
        case_id=case.pk,
        description=(
            "Demonstration follow-up about the case review."
            if answered
            else "Demonstration follow-up awaiting a conversation with the ordering office."
        ),
        seen=review.seen,
    )
    # The service now holds the case. A draft that committed before that lock
    # takes precedence and the sample flag and audit roll back together.
    if case.diagnoses.exists():
        raise ValidationError("A draft diagnosis was recorded during the demonstration seed.")
    if answered:
        calls.record_call(
            actor=actor,
            case_id=case.pk,
            finding_id=finding.pk,
            affiliation_id=link.pk,
            speaker_id=actor.pk,
            method=CallMethod.PHONE,
            occurred_at=finding.recorded_at,
            message="Shared the demonstration case review follow-up with the ordering office.",
            read_back=True,
            seen=call_review(actor, case.pk, "record").seen,
        )
