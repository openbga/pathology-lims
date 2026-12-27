"""One demonstration clinical case, with its specimens, the tests ordered on them and three
results: two reviewed, one of them above a limit with a value that cannot be given, and one
corrected that waits for its review. One order was cancelled, one waits for its result, and one
specimen still has a test to order. Added in the run that accessions the other
demonstration cases, and only where the demonstration has its clinical case type and tests
(catalog.seed)."""

from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from cases.days import laboratory_date
from cases.models import Case
from cases.seed import demo_submission
from cases.services import accession_case
from catalog.clinical_models import ClinicalTest, SpecimenType
from catalog.models import CaseKind, CaseType, Priority

from . import results, reviews, services
from .models import ClinicalOrder

ACTOR = "demo_client_services"
# Holds Can record clinical results in the demonstration (seed_demo.RECORD_RESULTS_ROLES).
RECORDER = "demo_histotechnologist"
# Holds Can review clinical results (seed_demo.REVIEW_RESULTS_ROLES).
REVIEWER = "demo_supervisor"
CASE = "DEMO-REQ-CLIN-01"
# The patient and client organization of this example's case are used again.
SAME_PATIENT = "DEMO-REQ-003"
# (specimen type, containers, tests ordered). Rubella IgG is left to order on the serum.
SPECIMENS = (
    ("SERUM", 1, ("GLU",)),
    ("WB-EDTA", 1, ("CBC",)),
    ("URINE", 1, ("UA", "URCX")),
    ("PL-CIT", 1, ("PT",)),
)
CASE_TYPE = {"code": "CLIN", "kind": CaseKind.CLINICAL}
CANCELLED = "URCX"
CANCEL_REASON = "Demonstration cancellation: the clinic asked for the urinalysis only."
# Invented results by test and result field, each in the order it was recorded. Glucose waits.
RESULTS = {
    "CBC": (
        {"WBC": Decimal("7.2"), "HGB": Decimal(141), "PLT": Decimal(25), "SMEAR": ""},
        {"WBC": Decimal("7.2"), "HGB": Decimal(141), "PLT": Decimal(252), "SMEAR": ""},
    ),
    "UA": ({"COLOR": "Yellow", "UGLU": "Negative", "UPRO": "Trace"},),
    "PT": ({"PT": results.Limit(">", Decimal(120))},),
}
# By test: the result fields that cannot be given, and why.
NOT_GIVEN = {
    "PT": (("INR",), "Demonstration reason: no ratio is worked out from a time above the limit.")
}
CORRECTION = "Demonstration correction: a digit of the platelet count was left out."
REVIEWED = ("UA", "PT")


def seed_setup(ctx):
    """The tests and the case type come from the catalog's own seed."""


def seed_records(ctx):
    actor = User.objects.filter(username=ACTOR, is_active=True).first()
    earlier = ctx.created.get("cases", {}).get(SAME_PATIENT)
    recorder = User.objects.filter(username=RECORDER, is_active=True).first()
    reviewer = User.objects.filter(username=REVIEWER, is_active=True).first()
    if (
        None in (actor, recorder, reviewer, earlier)
        or not CaseType.objects.filter(**CASE_TYPE).exists()
    ):
        return
    try:
        with transaction.atomic():
            _seed_case(actor, recorder, reviewer, Case.objects.get(pk=earlier.pk))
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


def _seed_case(actor, recorder, reviewer, earlier):
    received = timezone.now() - timedelta(hours=2)
    case = accession_case(
        actor=actor,
        patient=earlier.patient_id,
        client=earlier.client_id,
        site=earlier.site_id,
        ordering_clinician=earlier.ordering_clinician_id,
        case_type=CaseType.objects.get(**CASE_TYPE, is_active=True),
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
    for code, recordings in RESULTS.items():
        order = ClinicalOrder.objects.get(part__case_id=case.pk, test__code=code)
        missing, why = NOT_GIVEN.get(code, ((), ""))
        for number, values in enumerate(recordings):
            results.record_result(
                actor=recorder,
                case_id=case.pk,
                order_id=order.pk,
                expected=number,
                values={line["id"]: values.get(line["code"]) for line in order.ordered["fields"]},
                not_given=[
                    line["id"] for line in order.ordered["fields"] if line["code"] in missing
                ],
                not_given_reason=why,
                reason=CORRECTION if number else "",
            )
        if code in REVIEWED:
            reviews.review_result(
                actor=reviewer, case_id=case.pk, order_id=order.pk, result=len(recordings)
            )
