"""The filters of the histology queues (Grossing, Microtomy, Staining and checking), in one place
for the queue's page and for a count of the queue with the same filters (the dashboard's figures,
histology.dashboard). Each `*_filters` gives the keyword arguments core.lists.list_response and
core.lists.filtered_rows both take, so a figure and the list it opens filter the same records the
same way (dashboard rule 3, docs/roadmap.md).

Every filter is worked out on the queue's records themselves (Case or Block rows, from
histology.selectors grossing_cases, microtomy_blocks and staining_cases), never on what the page
adds to them, so it gives the same rows before and after the page shapes them.
"""

from datetime import timedelta
from functools import partial

from django.db.models import Exists, OuterRef, Q

from catalog.selectors import ahead_of_default

from .forms import (
    AHEAD,
    CHECKING,
    CUTTING_AGAIN,
    FIRST_SLIDES,
    OVER_LIMIT,
    SENT_BACK,
    STAINING,
    MicrotomyFilter,
    QueueFilter,
    StainingFilter,
)
from .selectors import sent_back, slides_of_case, with_slides_to_cut_again, without_slides
from .status import waiting_for_check, waiting_for_staining, waiting_to_be_cut_again


def in_fixative_since_before(moment):
    """On Case: a part not grossed yet whose recorded time placed in fixative is before `moment`.
    A part without that time is never counted."""
    from cases.models import Part

    return Exists(
        Part.objects.filter(
            case_id=OuterRef("pk"), grossing__isnull=True, fixed_at__isnull=False
        ).filter(fixed_at__lt=moment)
    )


def fixative_cutoff(limit_hours, now):
    """The instant before which a part placed in fixative has been there longer than the limit."""
    return now - timedelta(hours=limit_hours)


def _case_number(queryset, text, path):
    text = (text or "").strip()
    return queryset.filter(**{f"{path}__icontains": text}) if text else queryset


def grossing_filters(*, fixative_limit, now, limit_text=""):
    """The grossing queue's filters. `fixative_limit` is the laboratory's Longest time in fixative
    before grossing in hours (None while not set), `limit_text` the same as the profile shows it
    (core.lab_profile_views.limit_text: marked in the demonstration) and `now` the moment the
    page is worked out."""

    def refine(queryset, cleaned):
        queryset = _case_number(queryset, cleaned.get("q"), "number")
        if cleaned.get("ahead") == AHEAD:
            queryset = queryset.filter(ahead_of_default("priority"))
        if cleaned.get("fixative") == OVER_LIMIT:  # the form refuses it while there is no limit
            queryset = queryset.filter(
                in_fixative_since_before(fixative_cutoff(fixative_limit, now))
            )
        return queryset

    return {
        "form_class": partial(QueueFilter, fixative_limit=fixative_limit, limit_text=limit_text),
        "search_fields": (),  # in refine: the case number
        "filter_fields": {"case_type": "case_type", "priority": "priority"},
        "refine": refine,
    }


def _microtomy_refine(queryset, cleaned):
    queryset = _case_number(queryset, cleaned.get("q"), "part__case__number")
    if cleaned.get("ahead") == AHEAD:
        queryset = queryset.filter(ahead_of_default("part__case__priority"))
    waiting = cleaned.get("waiting")
    if waiting == FIRST_SLIDES:
        queryset = queryset.filter(without_slides())
    elif waiting == CUTTING_AGAIN:
        queryset = queryset.filter(with_slides_to_cut_again())
    return queryset


MICROTOMY_FILTERS = {
    "form_class": MicrotomyFilter,
    "search_fields": (),  # in refine: the case number
    "filter_fields": {"priority": "part__case__priority"},
    "refine": _microtomy_refine,
}


WAITING_FOR = {
    STAINING: lambda: Q(slides_of_case(waiting_for_staining())),
    CHECKING: lambda: Q(slides_of_case(waiting_for_check())),
    CUTTING_AGAIN: lambda: Q(slides_of_case(waiting_to_be_cut_again())),
    SENT_BACK: lambda: Q(sent_back()),
}


def _staining_refine(queryset, cleaned):
    queryset = _case_number(queryset, cleaned.get("q"), "number")
    if cleaned.get("ahead") == AHEAD:
        queryset = queryset.filter(ahead_of_default("priority"))
    if condition := WAITING_FOR.get(cleaned.get("waiting")):
        queryset = queryset.filter(condition())
    return queryset


STAINING_FILTERS = {
    "form_class": StainingFilter,
    "search_fields": (),  # in refine: the case number
    "filter_fields": {"priority": "priority"},
    "refine": _staining_refine,
}
