"""Synthetic follow-up for cases made in this seed. Never add work to a visitor's case."""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.acting import hold_actor
from accounts.models import User
from cases.permissions import can_accession
from cases.seed import demo_cases
from catalog.permissions import can_keep_catalog

from . import services, starter
from .models import DeficiencyReason, Method, Outcome, Result
from .selectors import evidence

# Both portal examples have a hold, one on part A and one on the whole case.
PART_HOLD = "DEMO-REQ-004"
CASE_HOLD = "DEMO-REQ-005"
ADMINISTRATIVE = "DEMO-REQ-011"
RECENT = "DEMO-REQ-007"
OLDER = "DEMO-REQ-018"


@transaction.atomic
def seed_setup(ctx):
    supervisor = User.objects.filter(username="demo_supervisor").first()
    actor = hold_actor(supervisor)
    if actor and can_keep_catalog(actor):
        starter.load_for_setup(actor=actor, reason="Demonstration seed")


def _raise(actor, case, code, note, *, holding=True, part_id=None):
    reason = DeficiencyReason.objects.get(
        code=code, is_active=True, name=dict(starter.REASONS)[code]
    )
    return services.raise_deficiency(
        actor=actor,
        case_id=case.pk,
        shown=evidence(actor, case.pk, "raise"),
        reason_id=reason.pk,
        reason_revision=reason.revision,
        note=note,
        holding=holding,
        specimen_failure=False,
        part_id=part_id,
    )


def _part_hold(actor, case):
    closed = _raise(
        actor, case, "MISSING_HISTORY", "Second page requested from the clinic.", holding=False
    )
    services.decide(
        actor=actor,
        case_id=case.pk,
        shown=evidence(actor, case.pk, "decide", closed.pk),
        deficiency_id=closed.pk,
        outcome=Outcome.ACCEPT,
        note="The second page supplied the missing history.",
    )
    issue = _raise(
        actor,
        case,
        "LABEL_MISMATCH",
        "Check the site on the container with the sender.",
        part_id=case.parts.get(sequence=1).pk,
    )
    services.record_contact(
        actor=actor,
        case_id=case.pk,
        shown=evidence(actor, case.pk, "contact", issue.pk),
        staff_id=actor.pk,
        deficiency_id=issue.pk,
        occurred_at=None,
        method=Method.PHONE,
        result=Result.ATTEMPTED,
    )


def _oral(actor, case):
    request = services.record_oral_request(
        actor=actor,
        case_id=case.pk,
        shown=evidence(actor, case.pk, "oral"),
        requested_at=case.received_at - timedelta(hours=2),
        reason="The telephone request was missing from the accession record.",
    )
    services.record_contact(
        actor=actor,
        case_id=case.pk,
        shown=evidence(actor, case.pk, "solicit", request.pk),
        staff_id=actor.pk,
        oral_request_id=request.pk,
        occurred_at=None,
        method=Method.PHONE,
        result=Result.ATTEMPTED,
    )


def seed_records(ctx):
    # Only the first seed of the organizations supplies these identities. Match cases by their
    # immutable submission keys, never by the reference a visitor may have corrected.
    created = {org.pk for org in ctx.created.get("clients", {}).values()}
    if not created:
        return
    actor = User.objects.filter(username="demo_client_services").first()
    if not actor or not can_accession(actor):
        return
    cases = demo_cases((PART_HOLD, CASE_HOLD, ADMINISTRATIVE, RECENT, OLDER))
    for key, case in cases.items():
        if case.client_id not in created:
            continue
        try:
            with transaction.atomic():
                if key == PART_HOLD:
                    _part_hold(actor, case)
                elif key == CASE_HOLD:
                    _raise(actor, case, "MISSING_REQUISITION", "Request the missing requisition.")
                elif key == ADMINISTRATIVE:
                    _raise(
                        actor,
                        case,
                        "MISSING_HISTORY",
                        "Ask for the previous procedure date.",
                        holding=False,
                    )
                else:
                    _oral(actor, case)
        except PermissionDenied, ValidationError, DeficiencyReason.DoesNotExist:
            if ctx.stdout:
                ctx.stdout.write(f"Skipped requisition follow-up for demonstration case {key}.")
