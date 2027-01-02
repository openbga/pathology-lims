"""An invented laboratory, a partial return with a protected demonstration document, and a send-out
that has waited longer for its report than the demonstration's limit."""

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from cases.days import laboratory_date
from cases.seed import DEMO_LATE_SEND_OUT, demo_cases
from core import demo
from core.models import Lab
from custody.models import LocationKind
from custody.services import create_location

from . import directory, dispatch, dispatch_selectors, returns, source_selectors, sources
from .models import Dispatch

DEMO_LABORATORY_CODE = "DEMO-REFERRAL"
DEMO_LOCATION_CODE = "DEMO-OUTSIDE"
DEMO_SELECTABLE_LOCATION_CODE = "DEMO-REFERRAL-ALT"
DEMO_RETURN_LOCATION_CODE = "DEMO-CABINET"
DEMO_CASE = "DEMO-REQ-020"
DEMO_REPORT_NUMBER = "DEMO-ORIGINAL-020"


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
    actor = User.objects.filter(username="demo_histotechnologist", is_active=True).first()
    if actor is None:
        return
    # Cases are identified by their immutable seed submission. This example's client must
    # also have been made in this invocation, so an existing case never receives new work.
    case = demo_cases((DEMO_CASE,)).get(DEMO_CASE)
    if case and case.client_id == client.pk and not Dispatch.objects.filter(case=case).exists():
        sent = _attempt(ctx, _seed_partial_return, actor, case, laboratory, cabinet)
        if sent:
            _seed_original(ctx, sent)
    late = demo_cases((DEMO_LATE_SEND_OUT,)).get(DEMO_LATE_SEND_OUT)
    if late and DEMO_LATE_SEND_OUT in ctx.created.get("cases", {}):
        _attempt(ctx, _seed_late_send_out, actor, late, laboratory)


def _attempt(ctx, seed, *args):
    try:
        with transaction.atomic():
            return seed(*args)
    except ObjectDoesNotExist, PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration send-out: the setup refused it.")
        return None


def _seed_late_send_out(actor, case, laboratory):
    """Its block left on the day the case was received, and no report has come."""
    return _send(
        actor,
        case,
        laboratory,
        [f"{case.number}-A1"],
        sent_on=laboratory_date(case.received_at),
        tracking_number="000-DEMO-025",
    )


def _send(actor, case, laboratory, identifiers, *, sent_on, tracking_number):
    options = dispatch_selectors.options(actor, case.pk)
    destination = next(
        (
            lab
            for lab in options.laboratories
            if lab.laboratory_id == laboratory.pk and lab.revision == laboratory.revision
        ),
        None,
    )
    items = {item.identifier: item.key for item in options.items if not item.unavailable}
    if options.signed or destination is None or not items.keys() >= set(identifiers):
        raise ValidationError("The demonstration send-out choices are unavailable.")
    return dispatch.send(
        actor=actor,
        case_id=case.pk,
        token=options.token,
        laboratory_revision_id=destination.pk,
        items=[items[identifier] for identifier in identifiers],
        test="Demonstration send-out",
        sent_on=sent_on,
        carrier="Demo Quay Courier",
        tracking_number=tracking_number,
    )


def _seed_partial_return(actor, case, laboratory, cabinet):
    slide = f"{case.number}-A1-1"
    sent = _send(
        actor,
        case,
        laboratory,
        [f"{case.number}-A1", slide],
        sent_on=laboratory_date(timezone.now()),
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


def _seed_original(ctx, sent):
    actor = User.objects.filter(username="demo_client_services", is_active=True).first()
    if actor is None:
        return
    try:
        # A refused receipt leaves the send-out and return available for manual practice.
        with transaction.atomic():
            history = source_selectors.history(actor, sent.case_id, sent.pk)
            place_id = sent.laboratory_revision_id
            if not history.token or place_id not in {place.pk for place in history.laboratories}:
                raise ValidationError("The demonstration original is unavailable.")
            sources.upload(
                actor=actor,
                case_id=sent.case_id,
                dispatch_id=sent.pk,
                token=history.token,
                report_number=DEMO_REPORT_NUMBER,
                laboratory_revision_ids=[place_id],
                upload=SimpleUploadedFile(
                    "demonstration.pdf", _placeholder_pdf(), content_type="application/pdf"
                ),
            )
    except ObjectDoesNotExist, PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration original: the setup refused it.")


def _placeholder_pdf():
    """One page containing only the demonstration label. No rendering service is needed."""
    content = b"BT /F1 12 Tf 16 28 Td (Demonstration document) Tj ET\n"
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 240 56] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%sendstream" % (len(content), content),
    )
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(b"%d 0 obj\n%s\nendobj\n" % (number, obj))
    xref = len(pdf)
    size = len(objects) + 1
    pdf.extend(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    for offset in offsets:
        pdf.extend(b"%010d 00000 n \n" % offset)
    pdf.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref))
    return bytes(pdf)
