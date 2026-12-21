"""Demonstration bill-to and coverage details on two cases this run created, with an invented payer
and invented numbers. The other open demonstration cases stay without a bill-to party, so Billing's
dashboard counts them."""

import datetime

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import User
from cases.seed import demo_cases

from . import services
from .models import BillingDetails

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


def seed_setup(ctx):
    pass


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
