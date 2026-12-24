"""One demonstration external system, and the image link of one demonstration slide in it. Its
address is on example.org, a domain reserved for examples, so the link opens a page anywhere the
demonstration runs and shows no image. Added only while the laboratory has no external system."""

from django.core.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from cases.seed import demo_cases
from histology.models import Slide

from . import services
from .models import ExternalSystem, SlideImage

KEEPER = "demo_admin"
LINKER = "demo_histotechnologist"
NAME = "Demonstration slide images"
ADDRESS = "https://example.org/"
CASE = "DEMO-REQ-003"


def _actor(username):
    return User.objects.filter(username=username, is_active=True).first()


def _skipped(ctx):
    if ctx.stdout is not None:
        ctx.stdout.write("Skipped the demonstration image link: the setup refused it.")


def seed_setup(ctx):
    actor = _actor(KEEPER)
    if actor is None or ExternalSystem.objects.exists():
        return
    try:
        services.create_system(actor=actor, name=NAME, address=ADDRESS)
    except PermissionDenied, ValidationError:
        _skipped(ctx)


def seed_records(ctx):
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
