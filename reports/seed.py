"""Amendment categories, remote sites and manual copies for the demonstration laboratory."""

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.seed import demo_cases
from catalog.services import create_amendment_category, create_remote_site
from core import demo
from core.models import Lab

from .call_seed import seed_call_logs
from .delivery import add_copy
from .delivery_selectors import active_affiliations, copy_review
from .models import AmendmentCategory, DeliveryMethod, RemoteSite

EXAMPLE = "DEMO-REQ-003"
AMENDMENT_CATEGORIES = (
    ("DEMO-PATIENT-ID", "Patient identification corrected"),
    ("DEMO-DIAGNOSIS", "Diagnosis corrected"),
    ("DEMO-CARE-DETAIL", "Other information relevant to care corrected"),
)
REMOTE_SITES = (
    ("DEMO-RS-01", "Demonstration reading room", "1 Invented Street, Example Town"),
    ("DEMO-RS-02", "Demonstration home office", "2 Invented Street, Example Town"),
)


def seed_setup(ctx):
    """Add the demonstration's client-visible wording and its remote sites without changing
    existing choices."""
    lab = Lab.objects.filter(pk=1).first()
    if lab is None or not demo.is_sealed(lab):
        return
    actor = User.objects.filter(username="demo_supervisor", is_active=True).first()
    if actor is None:
        return
    left_out = 0
    for code, name in AMENDMENT_CATEGORIES:
        if AmendmentCategory.objects.filter(code=code).exists():
            continue
        try:
            create_amendment_category(
                actor=actor, code=code, name=name, reason="Demonstration seed"
            )
        except PermissionDenied, ValidationError:
            left_out += 1
    if left_out and ctx.stdout is not None:
        ctx.stdout.write(f"Amendment categories: left out {left_out} demonstration choices.")
    _seed_remote_sites(ctx, actor)


def _seed_remote_sites(ctx, actor):
    left_out = 0
    for code, name, location in REMOTE_SITES:
        if RemoteSite.objects.filter(code=code).exists():
            continue
        try:
            create_remote_site(
                actor=actor, code=code, name=name, location=location, reason="Demonstration seed"
            )
        except PermissionDenied, ValidationError:
            left_out += 1
    if left_out and ctx.stdout is not None:
        ctx.stdout.write(f"Remote sites: left out {left_out} demonstration sites.")


def seed_records(ctx):
    seed_call_logs(ctx)
    _seed_copies(ctx)


def _seed_copies(ctx):
    # Use this run's directory. A later seed leaves designations and withdrawals as staff left them.
    client = ctx.created.get("clients", {}).get("EXDERM")
    if client is None:
        return
    case = demo_cases([EXAMPLE]).get(EXAMPLE)
    if case is None or case.client_id != client.pk:
        return
    actor = User.objects.filter(username="demo_client_services", is_active=True).first()
    if actor is None:
        return

    try:
        with transaction.atomic():
            links = active_affiliations(actor).filter(client=client)
            print_link = links.get(clinician__family_name="Example-Moreno", site__code="NORTH")
            fax_link = links.get(clinician__family_name="Example-Hale", site__isnull=True)
            for method, link in (
                (DeliveryMethod.PRINT, print_link),
                (DeliveryMethod.FAX, fax_link),
            ):
                review = copy_review(actor, case.pk, link.pk, method)
                add_copy(
                    actor=actor,
                    case_id=case.pk,
                    affiliation_id=link.pk,
                    method=method,
                    seen=review.seen,
                )
    except ObjectDoesNotExist, PermissionDenied, ValidationError:
        if ctx.stdout:
            ctx.stdout.write("Skipped the demonstration report copies: a choice is unavailable.")
