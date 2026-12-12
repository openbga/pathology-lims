"""Synthetic locations and a placement on a case created by this demonstration run."""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from cases.models import Case
from cases.seed import demo_cases
from stations.models import Kind

from . import selectors, services
from .models import Location, LocationKind

BENCH = "DEMO-GROSS"
EXAMPLE = "DEMO-REQ-001"
PLACES = (
    (BENCH, "Demo grossing bench", LocationKind.BENCH),
    ("DEMO-CABINET", "Demo slide cabinet", LocationKind.STORAGE),
    ("DEMO-OUTSIDE", "Demo receiving laboratory", LocationKind.EXTERNAL),
)


def seed_setup(ctx):
    actor = User.objects.filter(username="demo_supervisor", is_active=True).first()
    if actor is None:
        return
    added = {}
    for code, name, kind in PLACES:
        if Location.objects.filter(code=code).exists():
            continue
        try:
            added[code] = services.create_location(actor=actor, code=code, name=name, kind=kind)
        except PermissionDenied, ValidationError:
            if ctx.stdout:
                ctx.stdout.write("Skipped a demonstration location: the setup refused it.")
    ctx.created["custody"] = added


def seed_records(ctx):
    bench = ctx.created.get("custody", {}).get(BENCH)
    new_clients = {client.pk for client in ctx.created.get("clients", {}).values()}
    if not bench or not new_clients:
        return
    case = demo_cases([EXAMPLE]).get(EXAMPLE)
    actor = User.objects.filter(username="demo_supervisor", is_active=True).first()
    if not case or case.client_id not in new_clients or actor is None:
        return
    part = case.parts.order_by("sequence").first()
    if part is None:
        return
    scope = {"case_id": case.pk, "kind": Kind.PART, "item_id": part.pk}
    try:
        page = selectors.history(actor, **scope)
        if page.token and not page.events and bench in page.locations:
            services.handover(actor=actor, **scope, token=page.token, destination_id=bench.pk)
    except Case.DoesNotExist, PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration placement: the item was unavailable.")
