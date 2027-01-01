"""Demonstration orders submitted in the portal: demo_client, the dermatology practice's account,
orders for one of its clinicians. The first order has waited for its specimens longer than the
demonstration's limit. The third names the wrong side and is closed: the fourth replaces it. The
fifth is linked to a demonstration case accessioned without it. Invented patients and requests.
Only for organizations this run created, so an existing demonstration gains neither the right to
order nor an order."""

import datetime
import uuid

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.grant_ends import last_day_of
from accounts.models import User
from cases.days import laboratory_date
from cases.seed import demo_cases
from catalog.selectors import offered_sex_values
from clients.models import ClientSite, Clinician, PortalAccess
from clients.services import set_portal_access

from . import linking
from .closing import close_order
from .models import ClosingOutcome
from .services import submit_order

ACCOUNT = "demo_client"
ORGANIZATION = "EXDERM"
CLINICIAN = "Example-Hale"
SEED_ACTOR = "demo_client_services"
# (family name, given names, born this many years before collection, patient number, reference,
# collected this many days before today, history, clinical diagnosis, specimens).
ORDERS = (
    (
        "Demonstration-Lindqvist",
        "Ari",
        45,
        "DEMO-PT-203",
        "DEMO-ORD-004",
        12,
        "Firm nodule, slowly growing for a year.",
        "Dermatofibroma",
        (("Skin of left calf, punch biopsy", "left", 1),),
    ),
    (
        "Demonstration-Bauer",
        "Lena",
        67,
        "DEMO-PT-202",
        "DEMO-ORD-002",
        0,
        "Two scaly lesions, both treated once with cryotherapy.",
        "Actinic keratosis",
        (
            ("Skin of right cheek, shave biopsy", "right", 1),
            ("Skin of scalp, vertex, punch biopsy", "midline", 1),
        ),
    ),
    (
        "Demonstration-Reyes",
        "Noor",
        52,
        "DEMO-PT-201",
        "DEMO-ORD-000",
        1,
        "Changing pigmented lesion for three months.",
        "Atypical nevus",
        (("Skin of right forearm, shave biopsy", "right", 1),),
    ),
    (
        "Demonstration-Reyes",
        "Noor",
        52,
        "DEMO-PT-201",
        "DEMO-ORD-001",
        1,
        "Changing pigmented lesion for three months.",
        "Atypical nevus",
        (("Skin of left forearm, shave biopsy", "left", 1),),
    ),
)
CLOSED, REPLACEMENT = "DEMO-ORD-000", "DEMO-ORD-001"
CLOSED_BECAUSE = "Demonstration: the practice called. The order names the wrong side."

# A case of the practice and this clinician, accessioned without its order (cases.seed).
LATE_CASE = "DEMO-REQ-012"
LINKED_BECAUSE = "Demonstration: the specimen arrived without its requisition, before the order."


def _say(ctx, message):
    if ctx.stdout is not None:
        ctx.stdout.write(message)


def seed_setup(ctx):
    """Nothing to set up: the right to order is an account's, given with its orders below."""


def _grant(user, clinician):
    access = PortalAccess.objects.get(user=user)
    set_portal_access(
        actor=User.objects.get(username=SEED_ACTOR),
        user_id=user.pk,
        expected_client_id=user.client_id,
        contact=access.contact,
        whole_organization=access.whole_organization,
        sites=list(access.sites.all()),
        last_day=last_day_of(access.ends_at),
        ordering_clinician=clinician,
        expected_revision=access.revision,
        reason="Demonstration: the practice orders for this clinician",
    )


def _link_late_order(user, site, case):
    """The order of `case`, submitted after it was accessioned and then linked to it."""
    patient, actor = case.patient, User.objects.get(username=SEED_ACTOR)
    order, _ = submit_order(
        actor=user,
        submission_id=uuid.uuid4(),
        site=case.site_id or (site.pk if site else None),
        family_name=patient.family_name,
        given_names=patient.given_names,
        birth_date=patient.birth_date,
        sex=patient.sex_id,
        submitter_reference="DEMO-ORD-003",
        requested_examination="Histologic examination",
        collected_on=case.collected_on,
        clinical_history="Pearly papule on sun-exposed skin.",
        clinical_diagnosis="Rule out basal cell carcinoma",
        specimens=[
            {
                "source": "Skin of right nasal ala, shave biopsy",
                "laterality": "right",
                "containers": 1,
            }
        ],
        demonstration=True,
    )
    linking.link_case(
        actor=actor,
        order_id=order.pk,
        case_number=case.number,
        shown=linking.evidence(actor, order, linking.find_case(actor, order, case.number)),
        reason=LINKED_BECAUSE,
    )


def seed_records(ctx):
    client = ctx.created.get("clients", {}).get(ORGANIZATION)
    user = User.objects.filter(username=ACCOUNT, client=client).first() if client else None
    if user is None:
        return
    clinician = Clinician.objects.filter(
        family_name=CLINICIAN, affiliations__client=client, is_active=True
    ).first()
    sex = offered_sex_values().first()
    if clinician is None or sex is None:
        _say(ctx, "Skipped the demonstration portal orders: no clinician or sex value.")
        return
    try:
        _grant(user, clinician)
        site = ClientSite.objects.filter(client=client, is_active=True).order_by("pk").first()
        today = laboratory_date(timezone.now())
        submitted = {}
        for family, given, age, patient, reference, days, history, diagnosis, rows in ORDERS:
            collected = today - datetime.timedelta(days=days)
            order, _ = submit_order(
                actor=user,
                submission_id=uuid.uuid4(),
                site=site.pk if site else None,
                family_name=family,
                given_names=given,
                birth_date=datetime.date(collected.year - age, 3, 14),
                sex=sex.pk,
                patient_identifier=patient,
                submitter_reference=reference,
                requested_examination="Histologic examination",
                collected_on=collected,
                clinical_history=history,
                clinical_diagnosis=diagnosis,
                specimens=[
                    {"source": source, "laterality": side, "containers": containers}
                    for source, side, containers in rows
                ],
                demonstration=True,
            )
            submitted[reference] = order
        close_order(
            actor=User.objects.get(username=SEED_ACTOR),
            order_id=submitted[CLOSED].pk,
            seen=None,
            outcome=ClosingOutcome.REPLACED,
            replacement=submitted[REPLACEMENT].number,
            reason=CLOSED_BECAUSE,
        )
        late = demo_cases([LATE_CASE]).get(LATE_CASE)
        if late is not None:
            _link_late_order(user, site, late)
    except (PermissionDenied, ValidationError) as exc:
        _say(ctx, f"Skipped the demonstration portal orders: {type(exc).__name__}.")
