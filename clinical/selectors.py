"""Reads of the tests ordered on the specimens of clinical cases, of those that can be, and of
their results."""

from dataclasses import dataclass, field

from django.db.models import CharField, Exists, F, OuterRef, Q, Value
from django.db.models.functions import Concat

from cases.models import ClinicalSpecimen
from cases.permissions import can_accession
from cases.selectors import open_cases, part_rows
from cases.status import is_closed
from catalog.clinical_models import ClinicalTest, ResultField
from requisitions.models import Deficiency, RejectedPart
from requisitions.status import rejected_parts

from .models import ClinicalOrder, ClinicalResult, ClinicalResultValue
from .permissions import can_read_results, can_record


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


def waiting_orders(user):
    """The open orders without a result whose test can still be performed: not on a rejected
    specimen or a closed case. `held` marks those a requisition hold stops (clinical.results)."""
    specimen_type = ClinicalSpecimen.objects.filter(part_id=OuterRef("part_id"))
    holds = Deficiency.objects.filter(
        Q(part_id=OuterRef("part_id")) | Q(part=None),
        case_id=OuterRef("part__case_id"),
        holding=True,
        decision__isnull=True,
    )
    return (
        ClinicalOrder.objects.filter(cancelled_at__isnull=True, part__case__in=open_cases(user))
        .exclude(Exists(ClinicalResult.objects.filter(order=OuterRef("pk"))))
        .exclude(Exists(RejectedPart.objects.filter(part_id=OuterRef("part_id"))))
        .annotate(
            label=Concat(
                "part__case__number", Value("-"), "part__designator", output_field=CharField()
            ),
            specimen_type=specimen_type.values("specimen_type__name")[:1],
            section_name=F("test__section__name"),
            priority_name=F("part__case__priority__name"),
            is_demonstration=F("part__case__is_demonstration"),
            case_pk=F("part__case_id"),
            received_at=F("part__case__received_at"),
            held=Exists(holds),
        )
        .select_related("test_version")
    )


def shown_number(number, line):
    """A number with the decimal places its field reports."""
    return f"{number:.{line['decimals']}f}"


@dataclass(frozen=True)
class ResultLine:
    """One field of a result as it reads: its name and unit are the ordered version's."""

    name: str
    value: str
    unit: str


def result_lines(order, values):
    """The lines of a result in the test's order. `values`: its ClinicalResultValue by field id."""
    lines = []
    for line in order.ordered["fields"]:
        row = values[line["id"]]
        numeric = row.number is not None
        lines.append(
            ResultLine(
                name=line["name"],
                value=shown_number(row.number, line) if numeric else row.text,
                unit=line["unit"]["symbol"] if numeric and line["unit"] else "",
            )
        )
    return lines


def _results(case_id, orders, read):
    """The results of the case's orders by order id, oldest first, each with its `lines` when the
    reader may `read` them."""
    values = {}
    if read:
        for row in ClinicalResultValue.objects.filter(result__order__part__case_id=case_id):
            values.setdefault(row.result_id, {})[row.field_id] = row
    found = {}
    for result in (
        ClinicalResult.objects.filter(order__part__case_id=case_id)
        .select_related("recorded_by")
        .order_by("order_id", "sequence")
    ):
        result.lines = result_lines(orders[result.order_id], values[result.pk]) if read else []
        found.setdefault(result.order_id, []).append(result)
    return found


@dataclass(frozen=True)
class SpecimenOrders:
    pk: int
    designator: str
    specimen_type: str
    rejected: bool
    orders: list = field(default_factory=list)


def case_panel(user, facts):
    """The Clinical tests panel of a clinical case's page, a cancelled case's too: every specimen
    with its orders, oldest first, and their results. None for any other case."""
    if not facts.clinical_workflow:
        return None
    is_open = not is_closed(facts.status)
    can_change = can_accession(user) and is_open
    can_enter = can_record(user) and is_open
    reads_results = can_read_results(user)
    rejected = set(rejected_parts(facts.pk))
    orders = {
        order.pk: order
        for order in ClinicalOrder.objects.filter(part__case_id=facts.pk).select_related(
            "test_version", "ordered_by", "cancelled_by"
        )
    }
    results = _results(facts.pk, orders, reads_results)
    by_part = {}
    for order in orders.values():
        *order.earlier, order.result = results.get(order.pk) or [None]
        order.earlier.reverse()
        by_part.setdefault(order.part_id, []).append(order)
    return {
        "toc": ("clinical-tests-heading", "Clinical tests"),
        "case_id": facts.pk,
        "can_change": can_change,
        "can_record": can_enter,
        "acts": can_change or can_enter,
        "reads_results": reads_results,
        "has_results": bool(results),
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
