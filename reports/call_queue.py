"""Outstanding significant findings, one row per case for the list and dashboard."""

from enum import StrEnum
from functools import partial

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, F, OuterRef, QuerySet, Subquery
from django.http import HttpResponseBadRequest
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from accounts.roles import has_role
from cases.days import laboratory_zone
from cases.models import Case
from cases.selectors import readable_cases
from catalog.models import CaseKind
from catalog.selectors import ahead_of_default
from core.concurrency import one_reading, reading_account
from core.dashboards import laboratory_time
from core.forms import SearchFilter
from core.lab_profile_views import menu_reading
from core.lists import list_response
from signout.models import Assignment
from signout.permissions import can_take

from .call_models import COMMUNICATIONS, CallEntry, CallKind
from .call_selectors import can_flag_result

TITLE = "Outstanding findings"
ROUTE = "reports:outstanding_findings"
PRIORITY = "priority"


class Scope(StrEnum):
    ALL = "all"
    MINE = "mine"
    CLINICAL = "clinical"

    @property
    def label(self):
        return self.value.capitalize()


def queue_scopes(reader):
    scopes = []
    if has_role(reader, "supervisor"):
        scopes.append(Scope.ALL)
    if can_take(reader):
        scopes.append(Scope.MINE)
    # Nobody is assigned to a clinical case: whoever may flag a result shares these.
    if can_flag_result(reader):
        scopes.append(Scope.CLINICAL)
    return tuple(scopes)


def outstanding_cases(reader, scope: Scope) -> QuerySet[Case]:
    """The oldest unanswered episode on each readable case in the authorized scope."""
    if not isinstance(scope, Scope) or scope not in queue_scopes(reader):
        raise PermissionDenied

    answered = CallEntry.objects.filter(
        finding_id=OuterRef("pk"), kind__in=COMMUNICATIONS, replacement__isnull=True
    )
    unanswered = (
        CallEntry.objects.filter(
            case_id=OuterRef("pk"), kind=CallKind.RAISED, replacement__isnull=True
        )
        .filter(~Exists(answered))
        .order_by("recorded_at", "sequence")
    )
    rows = (
        readable_cases(reader)
        .annotate(oldest_flagged_at=Subquery(unanswered.values("recorded_at")[:1]))
        .filter(oldest_flagged_at__isnull=False)
    )
    if scope is Scope.MINE:
        current = Assignment.objects.filter(
            case_id=OuterRef("pk"), pathologist_id=reader.pk, replaced_by__isnull=True
        )
        rows = rows.filter(Exists(current))
    elif scope is Scope.CLINICAL:
        rows = rows.filter(case_type__kind=CaseKind.CLINICAL)
    return rows


class FindingsFilter(SearchFilter):
    scope = forms.ChoiceField(label="Cases")
    ahead = forms.ChoiceField(
        label="Priority order",
        required=False,
        choices=(("", "Any priority order"), ("yes", "Ahead of the default priority")),
    )

    def __init__(self, data, *, scopes=(), scope=None):
        data = data.copy()
        data["scope"] = scope or data.get("scope", "")
        super().__init__(data)
        if len(scopes) < 2:
            del self.fields["scope"]
        else:
            self.fields["scope"].choices = [(item, item.label) for item in scopes]


def _present(rows):
    return [
        {
            **row,
            "oldest_flagged_text": laboratory_time(row["oldest_flagged_at"]),
            "oldest_flagged_iso": row["oldest_flagged_at"].isoformat(timespec="milliseconds"),
        }
        for row in rows
    ]


def _ahead(rows, cleaned):
    return rows.filter(ahead_of_default(PRIORITY)) if cleaned.get("ahead") else rows


QUEUE_FILTERS = {"form_class": FindingsFilter, "search_fields": ("number",), "refine": _ahead}


@transaction.non_atomic_requests
@login_required
@require_GET
def outstanding_findings(request):
    with one_reading(), timezone.override(laboratory_zone()):
        reader = reading_account(request)
        scopes = queue_scopes(reader)
        if not scopes:
            raise PermissionDenied
        choices = request.GET.getlist("scope")
        if len(choices) > 1 or (choices and choices[0] not in Scope):
            return HttpResponseBadRequest("Choose All, Mine or Clinical.")
        scope = Scope(choices[0]) if choices else scopes[0]
        rows = outstanding_cases(reader, scope).values(
            "pk",
            "number",
            "oldest_flagged_at",
            "is_demonstration",
            priority_name=F("priority__name"),
        )
        return list_response(
            request,
            queryset=rows,
            columns={
                "number": "number",
                "flagged": "oldest_flagged_at",
                "priority": "priority__position",
            },
            default_sort="flagged",
            template="reports/outstanding_findings.html",
            title=TITLE,
            placeholder="Case number",
            inline=("scope", "ahead") if len(scopes) > 1 else ("ahead",),
            extra={
                **menu_reading(request, reader),
                "scope": scope,
                "clear_url": reverse(ROUTE, query={"scope": scope}),
                # Whose cases these are does not narrow them: an empty list is good news.
                "narrowed": bool(request.GET.get("q") or request.GET.get("ahead")),
            },
            present=_present,
            **(QUEUE_FILTERS | {"form_class": partial(FindingsFilter, scopes=scopes, scope=scope)}),
        )
