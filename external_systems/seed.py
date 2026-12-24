"""Two demonstration external systems, the image link of one demonstration slide in the first, and
an order number the second gave the same case and a record number it gave the case's patient. Their
addresses are on example.org, a domain reserved for examples, so the link opens a page anywhere the
demonstration runs and shows no image. Added only while the laboratory has no external system."""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from cases.seed import demo_cases
from clients.clinicians import create_scheme
from clients.models import IdentifierScheme
from histology.models import Slide
from patients.models import PatientIdentifier
from patients.services import DuplicateIdentifier
from patients.services import add_identifier as add_patient_identifier

from . import services
from .models import CaseIdentifier, ExternalSystem, SlideImage
from .selectors import case_schemes

KEEPER = "demo_admin"
LINKER = "demo_histotechnologist"
SCHEME_KEEPER = "demo_supervisor"
ACCESSIONER = "demo_client_services"
NAME = "Demonstration slide images"
ADDRESS = "https://example.org/"
ORDERS = "Demonstration hospital orders"
ORDERS_ADDRESS = "https://orders.example.org/"
SCHEME = {
    "code": "ORDER",
    "name": "Order number",
    "description": "The number the ordering system gives the request. Demonstration value.",
}
ORDER_NUMBER = "DEMO-ORD 00417/A"
PATIENT_SCHEME = "MRN"
PATIENT_ISSUER = "Example Community Hospital"
PATIENT_NUMBER = "DEMO-EXT-000731"
CASE = "DEMO-REQ-003"


def _actor(username):
    return User.objects.filter(username=username, is_active=True).first()


def _skipped(ctx):
    if ctx.stdout is not None:
        ctx.stdout.write("Skipped a demonstration external system record: the setup refused it.")


def seed_setup(ctx):
    actor = _actor(KEEPER)
    if actor is None or ExternalSystem.objects.exists():
        return
    try:
        services.create_system(actor=actor, name=NAME, address=ADDRESS)
        services.create_system(actor=actor, name=ORDERS, address=ORDERS_ADDRESS)
        keeper = _actor(SCHEME_KEEPER)
        if keeper and not IdentifierScheme.objects.filter(kind=IdentifierScheme.Kind.CASE).exists():
            create_scheme(actor=keeper, kind=IdentifierScheme.Kind.CASE, **SCHEME)
    except PermissionDenied, ValidationError:
        _skipped(ctx)


def seed_records(ctx):
    _seed_image(ctx)
    _seed_identifier(ctx)
    _seed_patient_identifier(ctx)


def _seed_identifier(ctx):
    actor = _actor(ACCESSIONER)
    system = ExternalSystem.objects.filter(
        name=ORDERS, address=ORDERS_ADDRESS, is_active=True
    ).first()
    scheme = case_schemes().filter(code=SCHEME["code"]).first()
    case = demo_cases([CASE]).get(CASE)
    if None in (actor, system, scheme, case) or CaseIdentifier.objects.exists():
        return
    try:
        services.add_identifier(
            actor=actor,
            case_id=case.pk,
            system_id=system.pk,
            scheme_id=scheme.pk,
            value=ORDER_NUMBER,
        )
    except PermissionDenied, ValidationError:
        _skipped(ctx)


def _seed_patient_identifier(ctx):
    actor = _actor(ACCESSIONER)
    system = ExternalSystem.objects.filter(
        name=ORDERS, address=ORDERS_ADDRESS, is_active=True
    ).first()
    scheme = IdentifierScheme.objects.filter(
        kind=IdentifierScheme.Kind.PATIENT, code=PATIENT_SCHEME, is_active=True
    ).first()
    case = demo_cases([CASE]).get(CASE)
    if None in (actor, system, scheme, case):
        return
    if PatientIdentifier.objects.filter(system__isnull=False).exists():
        return
    try:
        add_patient_identifier(
            actor=actor,
            patient_id=case.patient_id,
            scheme=scheme.pk,
            issuer=PATIENT_ISSUER,
            system=system.pk,
            value=PATIENT_NUMBER,
        )
    except DuplicateIdentifier, PermissionDenied, ValidationError:
        _skipped(ctx)


def _seed_image(ctx):
    actor = _actor(LINKER)
    system = ExternalSystem.objects.filter(name=NAME, address=ADDRESS, is_active=True).first()
    case = demo_cases([CASE]).get(CASE)
    if actor is None or system is None or case is None or SlideImage.objects.exists():
        return
    slide = Slide.objects.filter(part__case=case, rejected_at=None).order_by("pk").first()
    if slide is None:
        return
    try:
        services.add_image(
            actor=actor,
            case_id=case.pk,
            slide_id=slide.pk,
            system_id=system.pk,
            address=f"{ADDRESS}?image=demo-{slide.pk}",
        )
    except PermissionDenied, ValidationError:
        _skipped(ctx)
