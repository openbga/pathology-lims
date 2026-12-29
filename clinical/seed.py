"""Two demonstration clinical cases, with their specimens and the tests ordered on them.

The first has four results: two reviewed, one of them above a limit with a value that cannot be
given, one corrected that waits for its review, and one returned that waits for an answer. The one
above a limit is flagged for a call that nobody has recorded. One order was cancelled, one waits for
its result, and one specimen still has a test to order. Every result of the second is reviewed, so
it is ready to sign. Added in the run that accessions the other demonstration cases, and only where
the demonstration has its clinical case type and tests (catalog.seed)."""

from dataclasses import dataclass, field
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
from core import demo
from core.models import Lab
from reports import calls
from reports.call_selectors import call_review

from . import results, reviews, services
from .models import ClinicalOrder

ACTOR = "demo_client_services"
# Holds Can record clinical results in the demonstration (seed_demo.RECORD_RESULTS_ROLES).
RECORDER = "demo_histotechnologist"
# Holds Can review clinical results (seed_demo.REVIEW_RESULTS_ROLES).
REVIEWER = "demo_supervisor"
CASE = "DEMO-REQ-CLIN-01"
READY = "DEMO-REQ-CLIN-02"
CASE_TYPE = {"code": "CLIN", "kind": CaseKind.CLINICAL}
CANCEL_REASON = "Demonstration cancellation: the clinic asked for the urinalysis only."
RETURN = "Demonstration return: the worksheet shows another result for this tube. Check it again."
CORRECTION = "Demonstration correction: a digit of the platelet count was left out."


@dataclass(frozen=True)
class Example:
    """One invented clinical case, its results by test and result field, each in the order it was
    recorded. A test without results waits for one."""

    same_patient: str  # the example whose patient and client organization are used again
    history: str
    hours_ago: int
    specimens: tuple  # (specimen type, containers, tests ordered)
    results: dict
    reviewed: tuple  # the tests whose latest result is reviewed
    cancelled: str = ""
    # By test: the result fields that cannot be given, and why.
    not_given: dict = field(default_factory=dict)
    returned: tuple = ()  # the tests whose latest result is returned, without an answer
    flagged: tuple = ()  # the tests whose latest result is flagged, without a call


EXAMPLES = {
    # Rubella IgG is left to order on the serum, and glucose waits for its result.
    CASE: Example(
        same_patient="DEMO-REQ-003",
        history="Demonstration requisition. Annual check.",
        hours_ago=2,
        specimens=(
            ("SERUM", 1, ("GLU",)),
            ("WB-EDTA", 1, ("CBC",)),
            ("URINE", 1, ("UA", "URCX")),
            ("PL-CIT", 1, ("PT",)),
            ("SERUM", 1, ("RUB-G",)),
        ),
        cancelled="URCX",
        results={
            "CBC": (
                {"WBC": Decimal("7.2"), "HGB": Decimal(141), "PLT": Decimal(25), "SMEAR": ""},
                {"WBC": Decimal("7.2"), "HGB": Decimal(141), "PLT": Decimal(252), "SMEAR": ""},
            ),
            "UA": ({"COLOR": "Yellow", "UGLU": "Negative", "UPRO": "Trace"},),
            "PT": ({"PT": results.Limit(">", Decimal(120))},),
            "RUB-G": ({"RUB-G": "Reactive"},),
        },
        not_given={
            "PT": (
                ("INR",),
                "Demonstration reason: no ratio is worked out from a time above the limit.",
            )
        },
        reviewed=("UA", "PT"),
        returned=("RUB-G",),
        flagged=("PT",),
    ),
    READY: Example(
        same_patient="DEMO-REQ-005",
        history="Demonstration requisition. Check before a planned procedure.",
        hours_ago=5,
        specimens=(("SERUM", 1, ("GLU",)), ("WB-EDTA", 1, ("CBC",))),
        results={
            "GLU": ({"GLU": Decimal("5.1")},),
            "CBC": (
                {"WBC": Decimal("6.4"), "HGB": Decimal(138), "PLT": Decimal(231), "SMEAR": ""},
            ),
        },
        reviewed=("GLU", "CBC"),
    ),
}


def seed_setup(ctx):
    """The tests and the case type come from the catalog's own seed."""


def seed_records(ctx):
    actor = User.objects.filter(username=ACTOR, is_active=True).first()
    cases = ctx.created.get("cases", {})
    recorder = User.objects.filter(username=RECORDER, is_active=True).first()
    reviewer = User.objects.filter(username=REVIEWER, is_active=True).first()
    if None in (actor, recorder, reviewer) or not CaseType.objects.filter(**CASE_TYPE).exists():
        return
    for key, example in EXAMPLES.items():
        earlier = cases.get(example.same_patient)
        if earlier is None:
            continue
        try:
            with transaction.atomic():
                patient_case = Case.objects.get(pk=earlier.pk)
                _seed_case(actor, recorder, reviewer, patient_case, key, example)
        except (
            CaseType.DoesNotExist,
            ClinicalTest.DoesNotExist,
            Priority.DoesNotExist,
            SpecimenType.DoesNotExist,
            PermissionDenied,
            ValidationError,
        ):
            if ctx.stdout is not None:
                ctx.stdout.write(
                    f"Skipped the demonstration clinical case {key}: the setup refused it."
                )


def _seed_case(actor, recorder, reviewer, earlier, key, example):
    received = timezone.now() - timedelta(hours=example.hours_ago)
    case = accession_case(
        actor=actor,
        patient=earlier.patient_id,
        client=earlier.client_id,
        site=earlier.site_id,
        ordering_clinician=earlier.ordering_clinician_id,
        case_type=CaseType.objects.get(**CASE_TYPE, is_active=True),
        priority=Priority.objects.get(code="ROUTINE", is_active=True),
        submitter_reference=key,
        submission_id=demo_submission(key),
        clinical_history=example.history,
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
            for number, (code, containers, _tests) in enumerate(example.specimens, start=1)
        ],
    )
    parts = Case.objects.get(pk=case.pk).parts.order_by("sequence")
    for part, (_type, _containers, codes) in zip(parts, example.specimens, strict=True):
        services.order_tests(
            actor=actor,
            case_id=case.pk,
            part_id=part.pk,
            test_ids=[ClinicalTest.objects.get(code=code).pk for code in codes],
        )
    if example.cancelled:
        order = ClinicalOrder.objects.get(part__case_id=case.pk, test__code=example.cancelled)
        services.cancel_order(actor=actor, case_id=case.pk, order_id=order.pk, reason=CANCEL_REASON)
    for code, recordings in example.results.items():
        order = ClinicalOrder.objects.get(part__case_id=case.pk, test__code=code)
        missing, why = example.not_given.get(code, ((), ""))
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
        if code in example.reviewed:
            reviews.review_result(
                actor=reviewer, case_id=case.pk, order_id=order.pk, result=len(recordings)
            )
        if code in example.returned:
            reviews.return_result(
                actor=reviewer,
                case_id=case.pk,
                order_id=order.pk,
                result=len(recordings),
                reason=RETURN,
            )
        # Like the other call log examples (reports.call_seed), only in a sealed demonstration.
        if code in example.flagged and demo.is_sealed(Lab.objects.get(pk=1)):
            calls.flag_result(
                actor=recorder,
                case_id=case.pk,
                result_id=order.results.latest("sequence").pk,
                seen=call_review(recorder, case.pk, "flag").seen,
            )
