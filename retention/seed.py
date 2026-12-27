"""Demonstration retention rules, invented for the synthetic laboratory, and a hold on a case this
run created. Rules are added only while the laboratory has none of its own."""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from cases.seed import demo_cases

from . import services
from .models import RetentionHold, RetentionRule

REASON = "Demonstration values, invented for the synthetic laboratory"
SOURCE = "Demonstration value, invented for the synthetic laboratory"
# (item type, amount, unit, counted from)
DEMO_RULES = (
    ("report", 10, "years", "report"),
    ("requisition", 2, "years", "receipt"),
    ("histology_slide", 10, "years", "receipt"),
    ("cytology_slide", 5, "years", "receipt"),
    ("block", 2, "years", "receipt"),
    ("block", 10, "years", "report"),
    ("residual_tissue", 14, "days", "report"),
    ("clinical_specimen", 7, "days", "receipt"),
)
HELD = "DEMO-REQ-003"
HOLD_REASON = "Demonstration hold: a records request is open for this synthetic case."


def _say(ctx, message):
    if ctx.stdout is not None:
        ctx.stdout.write(message)


def _actor():
    return User.objects.filter(username="demo_supervisor", is_active=True).first()


def seed_setup(ctx):
    actor = _actor()
    if actor is None or RetentionRule.objects.exists():
        return
    for item_type, amount, unit, starts_from in DEMO_RULES:
        try:
            services.create_rule(
                actor=actor,
                item_type=item_type,
                amount=amount,
                unit=unit,
                starts_from=starts_from,
                source=SOURCE,
                reason=REASON,
            )
        except PermissionDenied, ValidationError:
            _say(ctx, "Skipped a demonstration retention rule: the setup refused it.")


def seed_records(ctx):
    new_clients = {client.pk for client in ctx.created.get("clients", {}).values()}
    case = demo_cases([HELD]).get(HELD)
    actor = _actor()
    if not case or case.client_id not in new_clients or actor is None:
        return
    if RetentionHold.objects.filter(case=case).exists():
        return
    try:
        services.place_hold(actor=actor, case_id=case.pk, reason=HOLD_REASON)
    except PermissionDenied, ValidationError:
        _say(ctx, "Skipped the demonstration retention hold: the case was unavailable.")
