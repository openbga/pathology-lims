"""The demonstration's export target, added once. The demonstration starts with no signed report, so
a visitor's own signature queues the first message for it."""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User

from . import services
from .models import ExportTarget

KEEPER = "demo_admin"
NAME = "Demonstration interface engine"
FOLDER = "demonstration"


def seed_setup(ctx):
    actor = User.objects.filter(username=KEEPER, is_active=True).first()
    if actor is None or ExportTarget.objects.exists():
        return
    try:
        services.create_target(actor=actor, name=NAME, folder=FOLDER)
    except PermissionDenied, ValidationError:
        if ctx.stdout is not None:
            ctx.stdout.write("Skipped the demonstration export target: the setup refused it.")


def seed_records(ctx):
    pass
