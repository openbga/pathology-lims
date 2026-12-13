"""An invented referral laboratory linked to a place created by this demo run."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from core import demo
from core.models import Lab
from custody.models import LocationKind
from custody.services import create_location

from . import directory

DEMO_LABORATORY_CODE = "DEMO-REFERRAL"
DEMO_LOCATION_CODE = "DEMO-OUTSIDE"
DEMO_SELECTABLE_LOCATION_CODE = "DEMO-REFERRAL-ALT"


def seed_setup(ctx):
    place = ctx.created.get("custody", {}).get(DEMO_LOCATION_CODE)
    if place is None:
        return
    lab = Lab.objects.filter(pk=1).first()
    if lab is None or not demo.is_sealed(lab):
        return
    actor = User.objects.filter(username="demo_supervisor", is_active=True).first()
    if actor is None:
        return

    try:
        # Use the precise revision the custody seed created. An edit needs a new review.
        reviewed = (
            directory.external_locations(actor)
            .filter(location_id=place.pk, revision=place.revision)
            .first()
        )
        if reviewed is None:
            return
        with transaction.atomic():
            laboratory = directory.create_laboratory(
                actor=actor,
                code=DEMO_LABORATORY_CODE,
                name="Demo Kestrel Quay Reference Laboratory",
                address="Unit 4, 19 Wren Quay\nKestrel Reach, Example Territory\nExampleland",
                location_revision_id=reviewed.pk,
            )
            # Leave another place available for supervisors to register themselves.
            create_location(
                actor=actor,
                code=DEMO_SELECTABLE_LOCATION_CODE,
                name="Demo Alder Quay receiving site",
                kind=LocationKind.EXTERNAL,
            )
    except PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration referral laboratory: setup refused it.")
        return
    ctx.created.setdefault("referrals", {})[DEMO_LABORATORY_CODE] = laboratory


def seed_records(ctx):
    pass
