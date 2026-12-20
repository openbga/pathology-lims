"""Demonstration archive boxes, invented for the synthetic laboratory, added only while the
laboratory has none. The demonstration signs out no case, so the boxes start empty: a visitor who
signs out a case can scan its blocks and slides into them."""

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


def seed_records(ctx):
    """Nothing to file: the demonstration has no signed-out case."""
