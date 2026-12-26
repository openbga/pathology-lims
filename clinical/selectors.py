"""Reads of the tests ordered on the specimens of a clinical case, and of those that can be."""

from dataclasses import dataclass

from django.db.models import Exists, OuterRef

from cases.models import ClinicalSpecimen
from cases.permissions import can_accession
from cases.selectors import part_rows
from cases.status import is_closed
from catalog.clinical_models import ClinicalTest, ResultField
from requisitions.status import rejected_parts

from .models import ClinicalOrder


def accepts(version, specimen_type_id):
    """Whether the test was performed on this specimen type at `version`."""
    return any(row["id"] == specimen_type_id for row in version.data["test"]["specimen_types"])


def open_orders(part_id):
    return ClinicalOrder.objects.filter(part_id=part_id, cancelled_at__isnull=True)


def offered_tests(part_id):
    """The active tests with result fields that are performed on the type of specimen `part_id`
    and have no open order on it, by name. Empty for a part that is no clinical specimen."""
    return (
        ClinicalTest.objects.filter(
            Exists(ResultField.objects.filter(test=OuterRef("pk"), is_active=True)),
            is_active=True,
            specimen_types__in=ClinicalSpecimen.objects.filter(pk=part_id).values(
                "specimen_type_id"
            ),
        )
        .exclude(pk__in=open_orders(part_id).values("test_id"))
        .select_related("section")
        .order_by("name", "pk")
    )


def not_performed_on(part_id, specimen_type_id):
    """The names of the tests with an open order on the specimen whose ordered version is not
    performed on `specimen_type_id`: what a correction to that type has to wait for."""
    orders = open_orders(part_id).select_related("test_version")
    return [
        order.ordered["name"]
        for order in orders
        if not accepts(order.test_version, specimen_type_id)
    ]


@dataclass(frozen=True)
class SpecimenOrders:
    pk: int
    designator: str
    specimen_type: str
    rejected: bool
    orders: list


def case_panel(user, facts):
    """The Clinical tests panel of a clinical case's page, a cancelled case's too: every specimen
    with its orders, oldest first. None for any other case."""
    if not facts.clinical_workflow:
        return None
    can_change = can_accession(user) and not is_closed(facts.status)
    rejected = set(rejected_parts(facts.pk))
    by_part = {}
    for order in ClinicalOrder.objects.filter(part__case_id=facts.pk).select_related(
        "test_version", "ordered_by", "cancelled_by"
    ):
        by_part.setdefault(order.part_id, []).append(order)
    return {
        "toc": ("clinical-tests-heading", "Clinical tests"),
        "case_id": facts.pk,
        "can_change": can_change,
        "specimens": [
            SpecimenOrders(
                pk=part.pk,
                designator=part.designator,
                specimen_type=part.specimen_type,
                rejected=part.pk in rejected,
                orders=by_part.get(part.pk, []),
            )
            for part in part_rows(user, facts.pk, records=True)
        ],
    }
