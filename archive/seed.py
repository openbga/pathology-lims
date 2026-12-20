"""Demonstration archive boxes, invented for the synthetic laboratory, added only while the
laboratory has none. The demonstration signs out no case, so the boxes start empty: a visitor who
signs out a case can scan its blocks and slides into them. One invented retrieval request waits on a
demonstration case, so the Histotechnologist's dashboard and Loans and retrievals have a record; a
visitor who signs out the case can record the loan and send its blocks and slides out."""

import datetime

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User

from . import services
from .models import Box

# (code, room, cabinet, drawer)
DEMO_BOXES = (
    ("DEMO-BLK-001", "Demonstration archive room", "Block cabinet 1", "Drawer 1"),
    ("DEMO-SLD-001", "Demonstration archive room", "Slide cabinet 1", "Drawer 1"),
)


def seed_setup(ctx):
    actor = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    if actor is None or Box.objects.exists():
        return
    for code, room, cabinet, drawer in DEMO_BOXES:
        try:
            services.create_box(actor=actor, code=code, room=room, cabinet=cabinet, drawer=drawer)
        except PermissionDenied, ValidationError:
            if ctx.stdout is not None:
                ctx.stdout.write("Skipped a demonstration archive box: the setup refused it.")


# The demonstration case the request is for, and the invented request.
REQUESTED_CASE = "DEMO-REQ-003"
REQUEST = {
    "requester": "Example Oncology Group (demonstration)",
    "purpose": "Demonstration request: slides for a review at a tumor board.",
}


def seed_records(ctx):
    """Nothing to file (the demonstration has no signed-out case); one open retrieval request, on
    a case of an organization this run created, while the laboratory has no loan."""
    from django.utils import timezone

    from cases.days import laboratory_date
    from cases.seed import demo_cases

    from . import loans
    from .models import Loan

    new_clients = {client.pk for client in ctx.created.get("clients", {}).values()}
    case = demo_cases([REQUESTED_CASE]).get(REQUESTED_CASE)
    actor = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    if not case or case.client_id not in new_clients or actor is None or Loan.objects.exists():
        return
    needed_by = laboratory_date(timezone.now()) + datetime.timedelta(days=14)
    try:
        loans.request_loan(actor=actor, case_number=case.number, needed_by=needed_by, **REQUEST)
    except PermissionDenied, ValidationError:
        if ctx.stdout is not None:
            ctx.stdout.write("Skipped the demonstration retrieval request: the case was refused.")
