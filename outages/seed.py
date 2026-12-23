"""One demonstration outage with three invented receipts, on a case of an organization this run
created: two that name the same case, so a supervisor has a conflict to resolve, and one still
unmatched, so a visitor can match it or accession its case. Added only while there is no outage."""

import datetime

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from cases.seed import demo_cases

from . import services
from .models import Outage

ACCOUNT = "demo_client_services"
CASE = "DEMO-REQ-003"
# (temporary number, minutes after the case's receipt, whether it names the case)
RECEIPTS = (("DEMO-T-001", 0, True), ("DEMO-T-002", 5, True), ("DEMO-T-003", 20, False))


def seed_setup(ctx):
    """Nothing to set up."""


def seed_records(ctx):
    new_clients = {client.pk for client in ctx.created.get("clients", {}).values()}
    case = demo_cases([CASE]).get(CASE)
    actor = User.objects.filter(username=ACCOUNT, is_active=True).first()
    if not case or case.client_id not in new_clients or actor is None or Outage.objects.exists():
        return
    arrived = case.received_at
    try:
        outage = services.open_outage(
            actor=actor,
            started_at=arrived - datetime.timedelta(hours=1),
            ended_at=arrived + datetime.timedelta(minutes=30),
        )
        for number, minutes, named in RECEIPTS:
            services.enter_receipt(
                actor=actor,
                outage_id=outage.pk,
                number=number,
                received_by=case.received_by_id,
                received_at=arrived + datetime.timedelta(minutes=minutes),
                case_number=case.number if named else "",
            )
    except PermissionDenied, ValidationError:
        if ctx.stdout is not None:
            ctx.stdout.write("Skipped the demonstration outage: the setup refused it.")
