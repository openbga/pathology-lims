"""One demonstration clinical case, with its specimens and the tests ordered on them: one order was
cancelled, and one specimen still has a test to order. Added once, and only where the demonstration
setup has the clinical case type and tests (catalog.seed)."""

from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from cases.days import laboratory_date
from cases.models import Case
from cases.seed import demo_cases, demo_submission, seeded_by_an_earlier_release
from cases.services import accession_case
from catalog.clinical_models import ClinicalTest, SpecimenType
from catalog.models import CaseKind, CaseType, Priority

from . import services
from .models import ClinicalOrder

ACTOR = "demo_client_services"
CASE = "DEMO-REQ-CLIN-01"
# The patient and client organization of this example's case are used again.
SAME_PATIENT = "DEMO-REQ-003"
# (specimen type, containers, tests ordered). Rubella IgG is left to order on the serum.
SPECIMENS = (("SERUM", 1, ("GLU",)), ("WB-EDTA", 1, ("CBC",)), ("URINE", 1, ("UA", "URCX")))
CANCELLED = "URCX"
CANCEL_REASON = "Demonstration cancellation: the clinic asked for the urinalysis only."


def seed_setup(ctx):
    """The tests and the case type come from the catalog's own seed."""


def seed_records(ctx):
    actor = User.objects.filter(username=ACTOR, is_active=True).first()
    earlier = demo_cases([SAME_PATIENT]).get(SAME_PATIENT)
    if (
        actor is None
        or earlier is None
        or seeded_by_an_earlier_release()
        or Case.objects.filter(submission_id=demo_submission(CASE)).exists()
    ):
        return
    try:
        with transaction.atomic():
            _seed_case(actor, earlier)
    except (
        CaseType.DoesNotExist,
        ClinicalTest.DoesNotExist,
        Priority.DoesNotExist,
        SpecimenType.DoesNotExist,
        PermissionDenied,
        ValidationError,
    ):
        if ctx.stdout is not None:
            ctx.stdout.write("Skipped the demonstration clinical case: the setup refused it.")


def _seed_case(actor, earlier):
    received = timezone.now() - timedelta(hours=2)
    case = accession_case(
        actor=actor,
        patient=earlier.patient_id,
        client=earlier.client_id,
        site=earlier.site_id,
        ordering_clinician=earlier.ordering_clinician_id,
        case_type=CaseType.objects.get(code="CLIN", kind=CaseKind.CLINICAL, is_active=True),
        priority=Priority.objects.get(code="ROUTINE", is_active=True),
        submitter_reference=CASE,
        submission_id=demo_submission(CASE),
        clinical_history="Demonstration requisition. Annual check.",
        collected_on=laboratory_date(received),
        received_at=received,
        received_via="courier",
        demonstration=True,
        parts=[
            {
                "specimen_type": SpecimenType.objects.get(code=code, is_active=True),
                "containers": containers,
                "container_label": f"Demo tube {number}",
            }
            for number, (code, containers, _tests) in enumerate(SPECIMENS, start=1)
        ],
    )
    parts = Case.objects.get(pk=case.pk).parts.order_by("sequence")
    for part, (_type, _containers, codes) in zip(parts, SPECIMENS, strict=True):
        services.order_tests(
            actor=actor,
            case_id=case.pk,
            part_id=part.pk,
            test_ids=[ClinicalTest.objects.get(code=code).pk for code in codes],
        )
    order = ClinicalOrder.objects.get(part__case_id=case.pk, test__code=CANCELLED)
    services.cancel_order(actor=actor, case_id=case.pk, order_id=order.pk, reason=CANCEL_REASON)
