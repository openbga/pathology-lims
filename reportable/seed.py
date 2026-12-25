"""The demonstration's list of reportable tumors, added once. The demonstration starts with no
signed report, so a visitor's own signature queues the first case."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User

from . import services
from .models import ReportableList, RuleKind

KEEPER = "demo_supervisor"
REGISTRY = "Demonstration tumor registry"
SOURCE = (
    "Invented for the demonstration, not a registry's own list. It names keratosis so that the "
    "example case matches."
)
TEXTS = "carcinoma\nmelanoma\nlymphoma\nsarcoma\nkeratosis"


def seed_setup(ctx):
    actor = User.objects.filter(username=KEEPER, is_active=True).first()
    if actor is None or ReportableList.objects.exists():
        return
    try:
        with transaction.atomic():
            found = services.create_list(actor=actor, registry=REGISTRY, source=SOURCE)
            services.add_rules(
                actor=actor, list_id=found.pk, kind=RuleKind.TEXT, system_id=None, values=TEXTS
            )
    except PermissionDenied, ValidationError:
        if ctx.stdout is not None:
            ctx.stdout.write("Skipped the demonstration list of reportable tumors.")


def seed_records(ctx):
    pass
