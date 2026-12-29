"""Reads of the tests ordered on the specimens of clinical cases, of those that can be, and of
their results."""

from dataclasses import dataclass, field

from django.db.models import CharField, Exists, F, OuterRef, Prefetch, Q, Value
from django.db.models.functions import Concat

from cases.models import ClinicalSpecimen
from cases.permissions import can_accession
from cases.selectors import case_records, open_cases, part_rows
from cases.status import is_closed
from catalog.clinical_models import ClinicalTest, ResultField
from reports.models import Report
from reports.stage import SIGNED_OUT
from requisitions.models import Deficiency, RejectedPart
from requisitions.status import holds, rejected_parts

from .models import (
    ClinicalOrder,
    ClinicalResult,
    ClinicalResultReturn,
    ClinicalResultReview,
    ClinicalResultValue,
)
from .permissions import can_read_results, can_record, can_review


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


def _listed(rows, cases, to=""):
    """These rows (orders, or results reached `to` their order) whose order is open, on a specimen
    that is not rejected, in one of the `cases`, with what a list shows of it. `held` marks those
    an open requisition hold stops."""
    part = f"{to}part"
    specimen_type = ClinicalSpecimen.objects.filter(part_id=OuterRef(f"{part}_id"))
    open_holds = Deficiency.objects.filter(
        Q(part_id=OuterRef(f"{part}_id")) | Q(part=None),
        case_id=OuterRef(f"{part}__case_id"),
        holding=True,
        decision__isnull=True,
    )
    return (
        rows.filter(**{f"{to}cancelled_at__isnull": True, f"{part}__case__in": cases})
        .exclude(Exists(RejectedPart.objects.filter(part_id=OuterRef(f"{part}_id"))))
        .annotate(
            label=Concat(
                f"{part}__case__number",
                Value("-"),
                f"{part}__designator",
                output_field=CharField(),
            ),
            specimen_type=specimen_type.values("specimen_type__name")[:1],
            section_name=F(f"{to}test__section__name"),
            priority_name=F(f"{part}__case__priority__name"),
            is_demonstration=F(f"{part}__case__is_demonstration"),
            case_pk=F(f"{part}__case_id"),
            received_at=F(f"{part}__case__received_at"),
            held=Exists(open_holds),
            signed=Exists(Report.objects.filter(case_id=OuterRef(f"{part}__case_id"))),
        )
        .select_related(f"{to}test_version")
    )


def _standing_cases(user):
    return case_records(user).filter(cancelled_at__isnull=True)


def waiting_orders(user):
    """The open orders that wait for someone who records results, not on a rejected specimen: those
    without a result in an open case, and those whose latest result was returned and is neither
    corrected nor confirmed yet. `returned_at` is when it was, None for the first. In a signed case
    it is a correction that was returned, marked `signed`. `held` marks those a requisition hold
    covers: it stops the first result, not an answer (clinical.results)."""
    recorded = ClinicalResult.objects.filter(order=OuterRef("pk"))
    later = ClinicalResult.objects.filter(
        order=OuterRef("result__order_id"), sequence__gt=OuterRef("result__sequence")
    )
    returned = ClinicalResultReturn.objects.filter(confirmed_at__isnull=True).exclude(Exists(later))
    first = ClinicalOrder.objects.filter(~Exists(recorded), part__case__in=open_cases(user))
    # Both sets are read once and stay small, however many orders have been completed.
    waiting = ClinicalOrder.objects.filter(
        Q(pk__in=first.values("pk")) | Q(pk__in=returned.values("result__order"))
    )
    of_order = returned.filter(result__order=OuterRef("pk"))
    return _listed(
        waiting.annotate(returned_at=of_order.values("returned_at")[:1]), _standing_cases(user)
    )


def results_to_review(user):
    """The latest result of each open order, while nobody has reviewed it and no return of it waits
    for an answer: not on a rejected specimen or in a cancelled case. In a signed case it is a
    correction, marked `signed`. `held` marks those whose review a requisition hold stops, and
    `confirmed_by_reader` those this person confirmed (clinical.reviews)."""
    later = ClinicalResult.objects.filter(
        order=OuterRef("order_id"), sequence__gt=OuterRef("sequence")
    )
    reviewed = ClinicalResultReview.objects.filter(result=OuterRef("pk"))
    returns = ClinicalResultReturn.objects.filter(result=OuterRef("pk"))
    latest = (
        ClinicalResult.objects.exclude(Exists(later))
        .exclude(Exists(reviewed))
        .exclude(Exists(returns.filter(confirmed_at__isnull=True)))
        .annotate(confirmed_by_reader=Exists(returns.filter(confirmed_by=user)))
    )
    return _listed(latest, _standing_cases(user), "order__").select_related(
        "order__test_version", "recorded_by"
    )


def typed(row, line):
    """A recorded value as the form takes it: a number has the decimal places its field reports,
    after < or > when it is a limit."""
    number = row.bound if row.comparator else row.number
    return row.text if number is None else f"{row.comparator}{number:.{line['decimals']}f}"


def _reads(row, line):
    """A recorded value as a page shows it. A limit is in words: < and > are easily misread."""
    if not row.comparator:
        return typed(row, line)
    return f"{row.get_comparator_display()} {row.bound:.{line['decimals']}f}"


@dataclass(frozen=True)
class ResultLine:
    """One field of a result as it reads: its name and unit are the ordered version's. `not_given`
    is why it has no result."""

    name: str
    value: str
    unit: str
    not_given: str


def result_lines(order, values):
    """The lines of a result in the test's order. `values`: its ClinicalResultValue by field id."""
    lines = []
    for line in order.ordered["fields"]:
        row = values[line["id"]]
        numeric = row.number is not None or row.bound is not None
        lines.append(
            ResultLine(
                name=line["name"],
                value=_reads(row, line),
                unit=line["unit"]["symbol"] if numeric and line["unit"] else "",
                not_given=row.not_given,
            )
        )
    return lines


def with_history(results):
    """These results with who recorded and reviewed each and every return of it."""
    returns = ClinicalResultReturn.objects.select_related("returned_by", "confirmed_by")
    return results.select_related("recorded_by", "review__reviewed_by").prefetch_related(
        Prefetch("returns", returns)
    )


def answer_returns(results):
    """Give each return of an order's `results`, oldest first, the `correction` that answered it, or
    None: the result after its own, unless someone confirmed that one unchanged."""
    for result, after in zip(results, [*results, None][1:], strict=True):
        for row in result.returns.all():
            row.correction = after if row.confirmed_at is None else None


def _results(case_id, orders, read):
    """The results of the case's orders by order id, oldest first, each with its review and its
    returns if any, and its `lines` when the reader may `read` them."""
    values = {}
    if read:
        for row in ClinicalResultValue.objects.filter(result__order__part__case_id=case_id):
            values.setdefault(row.result_id, {})[row.field_id] = row
    found = {}
    for result in with_history(
        ClinicalResult.objects.filter(order__part__case_id=case_id).order_by("order_id", "sequence")
    ):
        result.lines = result_lines(orders[result.order_id], values[result.pk]) if read else []
        found.setdefault(result.order_id, []).append(result)
    for results in found.values():
        answer_returns(results)
    return found


@dataclass(frozen=True)
class SpecimenOrders:
    pk: int
    designator: str
    specimen_type: str
    rejected: bool
    orders: list = field(default_factory=list)


def _unreported(case_id):
    # Reports read the orders and results of this app, so they are asked only here.
    from reports.clinical_fields import unreported

    return unreported(case_id)


def _flags(user, case_id):
    """The flags of the case's results (reports.call_selectors) for a reader of its call log, and
    whether they may flag one. Reports read this app, so it is asked only here."""
    from reports.call_selectors import can_flag_result, can_log, result_flags

    if not can_log(user, clinical=True):
        return {}, False
    return result_flags(case_id), can_flag_result(user)


def case_panel(user, facts):
    """The Clinical tests panel of a clinical case's page, a cancelled case's too: every specimen
    with its orders, oldest first, and their results. None for any other case."""
    if not facts.clinical_workflow:
        return None
    is_open = not is_closed(facts.status)
    signed = facts.status == SIGNED_OUT
    can_change = can_accession(user) and is_open
    # A signed case takes the correction of a result, and its review.
    can_enter = can_record(user) and (is_open or signed)
    can_check = can_review(user) and (is_open or signed)
    reads_results = can_read_results(user)
    rejected = set(rejected_parts(facts.pk))
    orders = {
        order.pk: order
        for order in ClinicalOrder.objects.filter(part__case_id=facts.pk).select_related(
            "test_version", "ordered_by", "cancelled_by"
        )
    }
    results = _results(facts.pk, orders, reads_results)
    unreported = _unreported(facts.pk) if signed else set()
    flags, can_flag = _flags(user, facts.pk)
    held = set(holds(facts.pk).values_list("part_id", flat=True)) if can_check else set()
    by_part = {}
    for order in orders.values():
        *order.earlier, order.result = results.get(order.pk) or [None]
        order.earlier.reverse()
        order.reviewed = order.result is not None and hasattr(order.result, "review")
        order.returned = (
            order.result is not None
            and not order.reviewed
            and order.result.waiting_return is not None
        )
        order.unreported = order.pk in unreported
        for result in results.get(order.pk, ()):
            # None without a flag, else whether a call about it is recorded.
            result.flag_answered = flags.get(result.pk)
        # A correction leaves the flag on the earlier result, which may be folded or not shown.
        order.earlier_to_call = any(result.flag_answered is False for result in order.earlier)
        order.to_flag = (
            can_flag
            and (is_open or signed)
            and order.cancelled_at is None
            and order.part_id not in rejected
            and order.result is not None
            and order.result.pk not in flags
        )
        order.to_enter = (
            can_enter
            and order.cancelled_at is None
            and order.part_id not in rejected
            and (is_open or order.result is not None)
        )
        order.to_review = (
            can_check
            and order.cancelled_at is None
            and order.part_id not in rejected
            and order.result is not None
            and not order.reviewed
            and not order.returned
            and order.result.recorded_by_id != user.pk
            and not order.result.confirmed_by(user)
        )
        # A hold stops the review, not a return. The hold of a whole case names no part.
        order.held = bool(held & {None, order.part_id})
        by_part.setdefault(order.part_id, []).append(order)
    return {
        "toc": ("clinical-tests-heading", "Clinical tests"),
        "case_id": facts.pk,
        "can_change": can_change,
        "signed": signed,
        "acts": can_change
        or any(order.to_enter or order.to_review or order.to_flag for order in orders.values()),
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
