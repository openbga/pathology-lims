"""Scoped further-work selection, shared between identifier-only lists and figures."""

from django.core.exceptions import PermissionDenied
from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.db.models.functions import TruncDate
from django.urls import reverse

from cases.days import laboratory_zone
from cases.selectors import readable_cases
from catalog.selectors import ahead_of_default
from histology.permissions import can_check
from reports.services import can_add_addendum
from signout.models import Assignment
from signout.permissions import can_take

from .models import Kind, order_number
from .queue_forms import GROUPS, BenchFilter, OrderFilter
from .status import awaiting, outstanding

PRIORITY = "case__priority"
DEMONSTRATION = "case__is_demonstration"


def my_waiting(reader):
    """One case per current unsigned assignee or signed orderer, from the earliest open order."""
    if not can_take(reader):
        raise PermissionDenied("Only pathologists read their own further work.")
    mine = Assignment.objects.filter(
        case_id=OuterRef("case_id"), pathologist_id=reader.pk, replaced_by__isnull=True
    )
    relevant = Q(Exists(mine), target_id__isnull=True)
    if can_add_addendum(reader):
        relevant |= Q(target_id__isnull=False, ordered_by_id=reader.pk)
    rows = outstanding().filter(case_id__in=readable_cases(reader)).filter(relevant)
    earliest = rows.filter(case_id=OuterRef("case_id")).order_by("ordered_at", "sequence", "pk")
    return rows.filter(pk=Subquery(earliest.values("pk")[:1]))


def bench_orders(reader):
    """Every outstanding order the bench can open, including both signing modes."""
    if not can_check(reader):
        raise PermissionDenied("Your role does not permit this action.")
    return outstanding().filter(case_id__in=readable_cases(reader))


def awaiting_addendum(reader):
    """Shared completed orders whose results an authorized signer may still issue."""
    if not can_add_addendum(reader):
        raise PermissionDenied("Only pathologists with Can sign out cases read this list.")
    return awaiting().filter(case_id__in=readable_cases(reader))


def _refine(rows, cleaned):
    if group := cleaned.get("kind"):
        rows = rows.filter(kind__in=GROUPS[group][1])
    if cleaned.get("ahead") == "yes":
        rows = rows.filter(ahead_of_default(PRIORITY))
    if before := cleaned.get("ordered_before"):
        rows = rows.alias(local_ordered=TruncDate("ordered_at", tzinfo=laboratory_zone())).filter(
            local_ordered__lt=before
        )
    return rows


ORDER_FILTERS = {
    "form_class": OrderFilter,
    "search_fields": ("case__number",),
    "filter_fields": {"priority": PRIORITY},
    "refine": _refine,
}
BENCH_FILTERS = {**ORDER_FILTERS, "form_class": BenchFilter}


def projected(rows):
    return rows.values(
        "pk",
        "case_id",
        "sequence",
        "kind",
        "ordered_at",
        case_number=F("case__number"),
        priority_name=F("case__priority__name"),
        demonstration=F(DEMONSTRATION),
        signed=F("target_id"),
    )


def present(rows):
    return [
        {
            "case_number": row["case_number"],
            "case_url": reverse("signout:case", args=[row["case_id"]]),
            "number": order_number(row["case_number"], row["sequence"]),
            "ordered_at": row["ordered_at"],
            "priority_name": row["priority_name"],
            "demonstration": row["demonstration"],
            "kind_label": Kind(row["kind"]).label,
            "mode_label": "After sign-out" if row["signed"] else "Before sign-out",
            "url": reverse("further_work:detail", args=[row["case_id"], row["pk"]]),
        }
        for row in rows
    ]
