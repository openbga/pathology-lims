"""The clinical cases that are Ready for review and wait for a signature.

Nobody is assigned to a clinical case, so the worklist and Unassigned cases leave it out
(signout.selectors). This list belongs to every pathologist who can sign it out. It reads the case's
status and nothing of its results or its patient.
"""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.utils import timezone
from django.views.decorators.http import require_GET

from cases.days import laboratory_zone
from cases.models import Case
from cases.selectors import open_cases
from cases.status import with_status
from cases.turnaround import with_due
from catalog.models import CaseKind
from catalog.selectors import ahead_of_default
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading
from core.lists import list_response
from histology.status import READY_FOR_REVIEW
from requisitions.status import holds
from signout.permissions import can_take

from .amendments import can_amend
from .delivery_queue import DeliveryFilter
from .services import can_add_addendum


def ready_to_sign(reader):
    """The clinical cases whose status is Ready for review, one row each. A case that a requisition
    hold stops is among them. Who may sign one is who may add an addendum: assignment, which only
    other cases have, is the one difference (reports.rules)."""
    if not can_add_addendum(reader):
        raise PermissionDenied
    cases = Case.objects.filter(pk__in=open_cases(reader), case_type__kind=CaseKind.CLINICAL)
    return with_status(cases).filter(status=READY_FOR_REVIEW)


def _ahead(rows, cleaned):
    return rows.filter(ahead_of_default("priority")) if cleaned.get("ahead") else rows


CASE_FILTERS = {"form_class": DeliveryFilter, "search_fields": ("number",), "refine": _ahead}


@transaction.non_atomic_requests
@login_required
@require_GET
def clinical_to_sign(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        rows = (
            ready_to_sign(reader)
            .annotate(held=Exists(holds(OuterRef("pk"))))
            .values(
                "pk",
                "number",
                "status",
                "held",
                type_name=F("case_type__name"),
                priority_name=F("priority__name"),
                received=F("received_at"),
                demonstration=F("is_demonstration"),
                # What the due date is worked out from (cases.turnaround.with_due).
                due_type_id=F("case_type_id"),
                due_priority_id=F("priority_id"),
                due_collected_on=F("collected_on"),
            )
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": ("case_type__prefix", "year", "sequence"),
                "type": "case_type__name",
                "priority": ("priority__position", "received_at"),
                "received": "received_at",
            },
            default_sort="priority",
            template="reports/clinical_to_sign.html",
            title="Worklist",
            placeholder="Case number",
            inline=("ahead",),
            extra={
                **menu_reading(request, reader),
                "can_order_further_work": can_take(reader),
                "can_follow_further_work": can_add_addendum(reader),
                "can_amend": can_amend(reader),
            },
            present=with_due,
            **CASE_FILTERS,
        )
