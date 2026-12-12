"""Manual copies for the ready-to-sign demonstration case."""

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from cases.seed import demo_cases

from .delivery import add_copy
from .delivery_selectors import active_affiliations, copy_review
from .models import DeliveryMethod

EXAMPLE = "DEMO-REQ-003"


def seed_setup(ctx):
    pass


def seed_records(ctx):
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
