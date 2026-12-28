"""The results of a clinical case in its report: what the report gives, and what a sign-out still
waits for.

A clinical case has no diagnosis and nobody is assigned to it, so any pathologist who may sign out
cases signs it, once it is Ready for review (clinical.status). The report gives the latest reviewed
result of every order that stands, as the results read on the case's page (clinical.selectors), in
place of diagnoses and gross descriptions. It lists every specimen: one that was rejected, or whose
orders were all cancelled, has no test here. It gives no reference intervals, and names neither who
recorded nor who reviewed a result: those stay on the case. An amendment can correct a signed result
(reports.clinical_fields).

`work` grows with every order, cancellation, result and review, so the sign page's claim
(reports.seen) sees one made and undone. Every such change takes the case row first, as the
sign-out does. The sign-out also holds the specimen types whose names it prints. Migration 0028
builds the same section from the same rows and refuses any other, and refuses a change of the
case's orders, results or reviews once the report is signed, except a corrected result and its
review (0029).
"""

import re
from dataclasses import dataclass

from django.db.models import Count, Max
from django.views.decorators.debug import sensitive_variables

from cases.models import Case, ClinicalSpecimen, Part
from catalog.models import CaseKind, SpecimenType
from clinical.models import (
    ClinicalOrder,
    ClinicalResult,
    ClinicalResultReview,
    ClinicalResultValue,
)
from clinical.selectors import result_lines

FORMAT = "pl.clinical-results/1"


def is_clinical(case_id):
    return Case.objects.filter(pk=case_id, case_type__kind=CaseKind.CLINICAL).exists()


def specimen_types(case_id):
    """The ids of the types of the case's specimens: none for any other case."""
    return list(
        ClinicalSpecimen.objects.filter(part__case_id=case_id)
        .order_by("specimen_type_id")
        .values_list("specimen_type_id", flat=True)
        .distinct()
    )


def type_revisions(case_id):
    """[id, revision] of each of them, for the sign page's claim."""
    return [
        list(row)
        for row in SpecimenType.objects.filter(pk__in=specimen_types(case_id))
        .order_by("pk")
        .values_list("pk", "revision")
    ]


def work(case_id):
    """A number that grows with every order, cancellation, result and review of the case."""
    orders = ClinicalOrder.objects.filter(part__case_id=case_id).aggregate(
        placed=Count("pk"), cancelled=Count("cancelled_at")
    )
    results = ClinicalResult.objects.filter(order__part__case_id=case_id).aggregate(
        recorded=Count("pk"), reviewed=Count("review")
    )
    return sum((*orders.values(), *results.values()))


def recorded_at(case_id):
    """When the latest of those changes was made, or None for a case without any."""
    orders = ClinicalOrder.objects.filter(part__case_id=case_id).aggregate(
        placed=Max("ordered_at"), cancelled=Max("cancelled_at")
    )
    results = ClinicalResult.objects.filter(order__part__case_id=case_id).aggregate(
        recorded=Max("recorded_at"), reviewed=Max("review__reviewed_at")
    )
    times = (*orders.values(), *results.values())
    return max((at for at in times if at is not None), default=None)


def _specimens(case_id):
    """(letter, specimen type, rejected, every order) of each specimen, in letter order."""
    orders = {}
    for order in (
        ClinicalOrder.objects.filter(part__case_id=case_id)
        .select_related("test_version")
        .order_by("pk")
    ):
        orders.setdefault(order.part_id, []).append(order)
    return [
        (letter, specimen_type, rejection is not None, orders.get(pk, []))
        for pk, letter, specimen_type, rejection in Part.objects.filter(case_id=case_id)
        .order_by("sequence")
        .values_list("pk", "designator", "clinical_specimen__specimen_type__name", "rejection__pk")
    ]


def _reviewed(case_id):
    """{order id: id of its latest result} for each order whose latest result is reviewed."""
    latest = dict(
        ClinicalResult.objects.filter(order__part__case_id=case_id)
        .order_by("order_id", "sequence")
        .values_list("order_id", "pk")
    )
    reviewed = set(
        ClinicalResultReview.objects.filter(result__in=latest.values()).values_list(
            "result_id", flat=True
        )
    )
    return {order: result for order, result in latest.items() if result in reviewed}


def _standing(orders):
    return [order for order in orders if order.cancelled_at is None]


@dataclass(frozen=True)
class Outstanding:
    """What a sign-out of a clinical case still waits for."""

    # The letters of the specimens no test was ordered on.
    untested: tuple
    # The tests without a reviewed result: Glucose (specimen A).
    waiting: tuple
    # Whether no order stands on a remaining specimen, so there is nothing to report.
    nothing: bool


def outstanding(case_id):
    reviewed = _reviewed(case_id)
    remaining = [
        (letter, orders) for letter, _type, rejected, orders in _specimens(case_id) if not rejected
    ]
    standing = [(letter, order) for letter, orders in remaining for order in _standing(orders)]
    return Outstanding(
        untested=tuple(letter for letter, orders in remaining if not orders),
        waiting=tuple(
            f"{order.ordered['name']} (specimen {letter})"
            for letter, order in standing
            if order.pk not in reviewed
        ),
        nothing=not standing,
    )


@sensitive_variables()
def _fields(reviewed, orders):
    """{order id: the lines the report prints} for each of these orders whose latest result is
    `reviewed`."""
    values = {}
    for row in ClinicalResultValue.objects.filter(result__in=reviewed.values()):
        values.setdefault(row.result_id, {})[row.field_id] = row
    return {
        order.pk: [
            {
                "name": line.name,
                "value": line.value,
                "unit": line.unit,
                "not_given": line.not_given,
            }
            for line in result_lines(order, values[reviewed[order.pk]])
        ]
        for order in orders
        if order.pk in reviewed
    }


@sensitive_variables()
def latest_results(case_id):
    """{(letter, test code): (order id, lines)} for each order that stands. The lines are None while
    nobody has reviewed the order's latest result."""
    standing = [
        (letter, order)
        for letter, _type, rejected, orders in _specimens(case_id)
        if not rejected
        for order in _standing(orders)
    ]
    fields = _fields(_reviewed(case_id), [order for _letter, order in standing])
    return {
        (letter, order.ordered["code"]): (order.pk, fields.get(order.pk))
        for letter, order in standing
    }


@sensitive_variables()
def project(case_id):
    """The report's section. A test still waiting for a reviewed result has no fields: the sign
    page says so, and no such case is signed."""
    specimens = _specimens(case_id)
    fields = _fields(
        _reviewed(case_id), [order for *_facts, orders in specimens for order in orders]
    )
    return {
        "format": FORMAT,
        "specimens": [
            {
                "designator": letter,
                "specimen_type": specimen_type,
                "rejected": rejected,
                "tests": [
                    {
                        "code": order.ordered["code"],
                        "name": order.ordered["name"],
                        "fields": fields.get(order.pk, []),
                    }
                    for order in ([] if rejected else _standing(orders))
                ],
            }
            for letter, specimen_type, rejected, orders in specimens
        ],
    }


@sensitive_variables()
def check_document(document, case_id):
    """Only a clinical case's report has this section, for the same specimens as its parts. A
    corrected test lists its corrections, oldest first: the version that made each one, with the
    lines it replaced."""
    if is_clinical(case_id) != ("clinical" in document):
        raise ValueError
    if "clinical" not in document:
        return
    section = document["clinical"]
    if section["format"] != FORMAT or [row["designator"] for row in section["specimens"]] != [
        part["designator"] for part in document["parts"]
    ]:
        raise ValueError
    number = re.escape(document["case"]["number"])
    for test in (test for row in section["specimens"] for test in row["tests"]):
        if test.keys() - {"code", "name", "fields", "corrections"}:
            raise ValueError
        for correction in test.get("corrections", []):
            if (
                correction.keys() != {"corrected_in", "replaced"}
                or not re.fullmatch(rf"{number}-R[1-9][0-9]*", correction["corrected_in"])
                or len(correction["replaced"]) != len(test["fields"])
            ):
                raise ValueError
