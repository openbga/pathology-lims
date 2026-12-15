"""The Screening worklist and the row contract shared by its dashboard figures."""

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.http import require_safe

from cases.days import laboratory_zone
from cases.selectors import open_cases
from catalog.models import Priority
from catalog.selectors import ahead_of_default
from core.concurrency import one_reading, reading_account
from core.forms import SearchFilter
from core.grids import chosen_query
from core.lab_profile_views import menu_reading
from core.lists import list_response
from histology.forms import AHEAD, priority_order_field

from .coverage import pending_screening
from .permissions import can_confirm_screening, can_screen, is_direct_screener, require_screener
from .primary import primary_queue, screening_time

QUEUE = "cytology:screening"
QUEUE_LABELS = {
    "": "Non-gynecologic",
    "gynecology": "Gynecologic",
    "confirmation": "Awaiting confirmation",
    "direct": "My pending releases",
}
EMPTY_MESSAGES = {
    "": (
        "Nothing to screen",
        "Non-gynecologic cytology cases appear here while an active preparation needs screening.",
    ),
    "gynecology": (
        "Nothing to screen",
        "Open gynecologic cases appear here while they need screening, including cases with "
        "work still outstanding.",
    ),
    "confirmation": (
        "Nothing to confirm",
        "Open gynecologic cases appear here when their current screening awaits confirmation.",
    ),
    "direct": (
        "No pending releases",
        "Your open gynecologic cases appear here when your current screening is eligible for "
        "direct release.",
    ),
}
SCREENED_QUEUES = {"confirmation", "direct"}


def screening_cases(user, queue=""):
    """Open cases for the authorized queue, once per case."""
    if queue == "confirmation":
        if not can_confirm_screening(user):
            raise PermissionDenied
    elif queue == "direct":
        if not is_direct_screener(user):
            raise PermissionDenied
    else:
        require_screener(user)
    condition = primary_queue(queue, user.pk) if queue else pending_screening()
    return open_cases(user).filter(condition)


class ScreeningFilter(SearchFilter):
    # Open cases can still name priorities that are no longer offered for new cases.
    priority = forms.ModelChoiceField(
        queryset=Priority.objects.order_by("-is_active", "position", "name", "pk"),
        required=False,
        empty_label="Any priority",
    )
    ahead = priority_order_field()


class QueueLocation(forms.Form):
    queue = forms.CharField(widget=forms.HiddenInput)
    sort = forms.CharField(widget=forms.HiddenInput)
    per_page = forms.CharField(widget=forms.HiddenInput)


def queue_location(request, **params):
    """Carry the current tab and chosen presentation through the filter form."""
    location = QueueLocation(initial=chosen_query(request).dict() | params)
    return [location[name] for name in ("queue", "sort", "per_page") if location[name].value()]


def _priority_order(queryset, cleaned):
    if cleaned.get("ahead") == AHEAD:
        return queryset.filter(ahead_of_default())
    return queryset


SCREENING_FILTERS = {
    "form_class": ScreeningFilter,
    "search_fields": ("number",),
    "filter_fields": {"priority": "priority"},
    "refine": _priority_order,
}

CASE_QUEUE_COLUMNS = {
    "number": ("case_type__prefix", "year", "sequence"),
    "priority": ("priority__position", "received_at"),
}
SCREENING_COLUMNS = {**CASE_QUEUE_COLUMNS, "received": "received_at"}


def queue_url(queue):
    url = reverse(QUEUE)
    return f"{url}?queue={queue}" if queue else url


def _queue_tabs(user, current, capabilities):
    allowed = {
        "": can_screen(user),
        "gynecology": can_screen(user),
        "confirmation": can_confirm_screening(user, capabilities),
        "direct": is_direct_screener(user),
    }
    return [
        {"label": label, "url": queue_url(queue), "current": queue == current}
        for queue, label in QUEUE_LABELS.items()
        if allowed[queue]
    ]


@transaction.non_atomic_requests
@require_safe
@login_required
def screening_queue(request):
    queues = request.GET.getlist("queue")
    if len(queues) > 1 or (queues and queues[0] not in QUEUE_LABELS):
        return HttpResponseBadRequest("Choose a screening queue.")
    queue = queues[0] if queues else ""
    with one_reading():
        reader = reading_account(request)
        menu = menu_reading(request, reader)
        if (
            not queues
            and not can_screen(reader)
            and can_confirm_screening(reader, menu["user_capabilities"])
        ):
            return redirect(queue_url("confirmation"))
        rows = screening_cases(reader, queue)
        columns = SCREENING_COLUMNS
        if queue in SCREENED_QUEUES:
            rows = rows.annotate(screened_at=screening_time())
            columns = {**columns, "screened": "screened_at"}
        rows = rows.values(
            "pk",
            "number",
            "received_at",
            "is_demonstration",
            *(("screened_at",) if queue in SCREENED_QUEUES else ()),
            priority_name=F("priority__name"),
        )
        empty_title, empty_body = EMPTY_MESSAGES[queue]
        return list_response(
            request,
            queryset=rows,
            columns=columns,
            default_sort="priority",
            template="cytology/screening.html",
            title="Screening",
            placeholder="Case number",
            inline=("priority", "ahead"),
            extra={
                **menu,
                "laboratory_zone": laboratory_zone().key,
                "queues": _queue_tabs(reader, queue, menu["user_capabilities"]),
                "grid": "cytology.screened" if queue in SCREENED_QUEUES else "cytology.screening",
                "row_route": "cytology:gynecology" if queue else "cytology:case",
                "show_screened_at": queue in SCREENED_QUEUES,
                "clear_url": queue_url(queue),
                "hidden": queue_location(request),
                "empty_title": empty_title,
                "empty_body": empty_body,
            },
            **SCREENING_FILTERS,
        )
