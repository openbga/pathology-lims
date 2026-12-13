"""An invented laboratory and a partially returned synthetic send-out."""

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from cases.days import laboratory_date
from cases.seed import demo_cases
from core import demo
from core.models import Lab
from custody.models import LocationKind
from custody.services import create_location

from . import directory, dispatch, dispatch_selectors, returns
from .models import Dispatch

DEMO_LABORATORY_CODE = "DEMO-REFERRAL"
DEMO_LOCATION_CODE = "DEMO-OUTSIDE"
DEMO_SELECTABLE_LOCATION_CODE = "DEMO-REFERRAL-ALT"
DEMO_RETURN_LOCATION_CODE = "DEMO-CABINET"
DEMO_CASE = "DEMO-REQ-020"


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
    laboratory = ctx.created.get("referrals", {}).get(DEMO_LABORATORY_CODE)
    cabinet = ctx.created.get("custody", {}).get(DEMO_RETURN_LOCATION_CODE)
    client = ctx.created.get("clients", {}).get("EXREF")
    if laboratory is None or cabinet is None or client is None:
        return
    # Cases are identified by their immutable seed submission. This example's client must
    # also have been made in this invocation, so an existing case never receives new work.
    case = demo_cases((DEMO_CASE,)).get(DEMO_CASE)
    if case is None or case.client_id != client.pk or Dispatch.objects.filter(case=case).exists():
        return
    actor = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    if actor is None:
        return

    try:
        with transaction.atomic():
            _seed_dispatch(actor, case, laboratory, cabinet)
    except ObjectDoesNotExist, PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration send-out: the setup refused it.")


def _seed_dispatch(actor, case, laboratory, cabinet):
    options = dispatch_selectors.options(actor, case.pk)
    destination = next(
        (
            lab
            for lab in options.laboratories
            if lab.laboratory_id == laboratory.pk and lab.revision == laboratory.revision
        ),
        None,
    )
    block = f"{case.number}-A1"
    slide = f"{case.number}-A1-1"
    items = {item.identifier: item.key for item in options.items if not item.unavailable}
    if options.signed or destination is None or block not in items or slide not in items:
        raise ValidationError("The demonstration send-out choices are unavailable.")

    sent = dispatch.send(
        actor=actor,
        case_id=case.pk,
        token=options.token,
        laboratory_revision_id=destination.pk,
        items=[items[block], items[slide]],
        test="Demonstration send-out",
        sent_on=laboratory_date(timezone.now()),
        carrier="Demo Quay Courier",
        tracking_number="000-DEMO-020",
    )
    detail = dispatch_selectors.detail(actor, case.pk, sent.pk)
    line = next(line for line in detail.lines if line.identifier == slide)
    location = next(
        (
            place
            for place in detail.locations
            if place.location_id == cabinet.pk and place.revision == cabinet.revision
        ),
        None,
    )
    if not line.return_token or location is None:
        raise ValidationError("The demonstration return choices are unavailable.")
    returns.scan(
        actor=actor,
        case_id=case.pk,
        dispatch_id=sent.pk,
        line_id=line.pk,
        token=line.return_token,
        identifier=line.identifier,
        location_revision_id=location.pk,
    )
    return sent
