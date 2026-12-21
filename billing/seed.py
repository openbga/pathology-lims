"""Demonstration bill-to and coverage details on two cases this run created, with an invented payer
and invented numbers. The other open demonstration cases stay without a bill-to party, so Billing's
dashboard counts them.

Demonstration charge rules with invented codes (DEMO-...), never codes of a code set (open decision
9), and the lines they make on two cases this run created with grossed parts, blocks and slides:
one case's lines reviewed, so Billing's dashboard counts both lines to review and ready lines."""

import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User
from cases.seed import demo_cases
from catalog.models import Stain

from . import charges, rules, services
from .models import BillingDetails, ChargeEvent, ChargeLine, ChargeRule

PAYER = "Example Health Plan (demonstration)"
# The case billed to a payer, recorded by an account that may see patient information, and the
# case billed to its client organization, recorded by Billing's demonstration account.
PAYER_CASE = "DEMO-REQ-009"
CLIENT_CASE = "DEMO-REQ-010"
REASON = "Demonstration details from the synthetic requisition"


def _say(ctx, message):
    if ctx.stdout is not None:
        ctx.stdout.write(message)


def _actor(username):
    return User.objects.filter(username=username, is_active=True).first()


# (event, code, description, component): invented codes, marked as demonstration values.
RULES = (
    (ChargeEvent.PART_GROSSED, "DEMO-GROSS", "Gross examination (demonstration)", "Technical"),
    (ChargeEvent.BLOCK, "DEMO-BLOCK", "Tissue block (demonstration)", "Technical"),
    (ChargeEvent.STAIN, "DEMO-HE", "Routine stain (demonstration)", "Technical"),
    (
        ChargeEvent.SIGNED_OUT,
        "DEMO-READ",
        "Interpretation and report (demonstration)",
        "Professional",
    ),
)
# Cases with material the histology and sign-out seeds prepare: lines made on both, reviewed on
# the first.
CHARGED_CASES = ("DEMO-REQ-013", "DEMO-REQ-014")


def seed_setup(ctx):
    """The demonstration's charge rules, once: a second run finds them."""
    actor = _actor("demo_supervisor")
    if actor is None or ChargeRule.objects.exists():
        return
    stain = Stain.objects.filter(code="HE", is_active=True).first()
    for event, code, description, component in RULES:
        if event == ChargeEvent.STAIN and stain is None:
            continue
        try:
            rules.create_rule(
                actor=actor,
                event=event,
                code=code,
                description=description,
                component=component,
                stain=stain.pk if event == ChargeEvent.STAIN else None,
                reason="Demonstration charge rule with an invented code",
            )
        except PermissionDenied, ValidationError:
            _say(ctx, f"Skipped the demonstration charge rule {code}: it was refused.")


def _seed_lines(ctx, new_clients):
    actor = _actor("demo_billing")
    if actor is None:
        return
    cases = demo_cases(CHARGED_CASES)
    for index, key in enumerate(CHARGED_CASES):
        case = cases.get(key)
        if not case or case.client_id not in new_clients:
            continue
        if ChargeLine.objects.filter(case=case).exists():
            continue
        try:
            made = charges.make_lines(actor=actor, case_id=case.pk)
            if made and index == 0:
                charges.review_lines(
                    actor=actor, case_id=case.pk, line_ids=[line.pk for line in made]
                )
        except PermissionDenied, ValidationError:
            _say(ctx, f"Skipped the demonstration charge lines of {key}: the case refused them.")


def _details(day):
    start = datetime.date(day.year, 1, 1)
    return {
        PAYER_CASE: (
            "demo_admin",
            {
                "bill_to": "payer",
                "payer": PAYER,
                "member_number": "DEMO-MBR-0009",
                "group_number": "DEMO-GRP-100",
                "subscriber_name": "Demonstration subscriber",
                "subscriber_relationship": "Self",
                "effective_from": start,
                "authorization_reference": "DEMO-AUTH-0009",
            },
        ),
        CLIENT_CASE: ("demo_billing", {"bill_to": "client"}),
    }


def seed_records(ctx):
    new_clients = {client.pk for client in ctx.created.get("clients", {}).values()}
    cases = demo_cases([PAYER_CASE, CLIENT_CASE])
    day = ctx.day or timezone.localdate()
    for key, (username, data) in _details(day).items():
        case = cases.get(key)
        actor = _actor(username)
        if not case or case.client_id not in new_clients or actor is None:
            continue
        if BillingDetails.objects.filter(case=case).exists():
            continue
        try:
            services.record_details(
                actor=actor, case_id=case.pk, expected_revision=0, reason=REASON, **data
            )
        except PermissionDenied, ValidationError:
            _say(ctx, f"Skipped the demonstration bill-to details of {key}: the case refused them.")
    _seed_lines(ctx, new_clients)
