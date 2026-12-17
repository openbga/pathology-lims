"""Trial stock for the synthetic laboratory. A saved layout is always left alone."""

from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User

from .models import Barcode, LabelKind, LabelLayout
from .services import save_layout

DEMO_STOCK = {
    LabelKind.CONTAINER: ("57", "32"),
    LabelKind.CASSETTE: ("25", "12"),
    LabelKind.SLIDE: ("25", "20"),
}


def seed_setup(ctx):
    actor = User.objects.filter(username="demo_supervisor", is_active=True).first()
    if actor is None:
        return
    configured = set(LabelLayout.objects.values_list("kind", flat=True).distinct())
    for kind, (width, height) in DEMO_STOCK.items():
        if kind in configured:
            continue
        try:
            save_layout(
                actor=actor,
                kind=kind,
                expected_revision=0,
                width_mm=Decimal(width),
                height_mm=Decimal(height),
                barcode=Barcode.QR,
                include_name=False,
                reason="Demonstration label stock.",
                _demonstration=True,
            )
        except PermissionDenied, ValidationError:
            if ctx.stdout:
                ctx.stdout.write(f"Skipped the demonstration {kind} label layout.")


def seed_records(ctx):
    # The existing demonstration cases supply the items. Only a print request issues a PDF.
    pass
