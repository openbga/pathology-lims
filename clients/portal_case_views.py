"""The portal's Cases list, one case and its signed PDFs. Searches travel by POST only."""

import logging

from django import forms
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from attachments.downloads import file_response
from cases.models import Case
from core import access
from core.forms import SearchFilter
from core.grids import PAGE_SIZES, GridRequest
from core.lists import presented_page
from core.models import AccessKind
from core.patient_information import handles_patient_information
from core.preferences import shown_private_grid
from patients.forms import MessagesOnly
from patients.models import Patient
from reports.data_copy import CONTENT_TYPE
from reports.models import ReportVersion
from reports.selectors import Damaged, portal_data, portal_pdf

from .portal import client_read
from .portal_cases import (
    ON_HOLD,
    QUEUES,
    REPORT_QUEUES,
    UNOPENED,
    VERSION_CASE_PATH,
    case_row,
    case_rows,
    report_case_facts,
    report_rows,
    signed_versions,
)

logger = logging.getLogger(__name__)


def _columns(case_path=""):
    return {
        "number": tuple(case_path + key for key in ("case_type__prefix", "year", "sequence")),
        "patient": tuple(
            case_path + key for key in ("patient__family_name", "patient__given_names")
        ),
        "reference": "reference",
        "collected": case_path + "collected_on",
    }


COLUMNS = _columns()
REPORT_COLUMNS = _columns(VERSION_CASE_PATH)


class CaseFilter(MessagesOnly, SearchFilter):
    patient_information_fields = ("q",)
    queue = forms.ChoiceField(required=False, choices=QUEUES, label="Queue")
    remove_filter = forms.ChoiceField(required=False, choices=(("queue", "Queue"),))
    page = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    per_page = forms.TypedChoiceField(
        required=False, choices=[(size, size) for size in PAGE_SIZES], coerce=int
    )
    sort = forms.CharField(required=False, max_length=32)
    current_sort = forms.CharField(required=False, max_length=32)

    def clean(self):
        data = super().clean()
        if data.get("remove_filter") == "queue" and "queue" in data:
            data["queue"] = ""
            data.pop("page", None)
        order = data.get("sort") or data.get("current_sort") or "-collected"
        if order.removeprefix("-") not in COLUMNS:
            self.add_error("sort", "Choose a column shown on this page.")
        else:
            data["sort"] = order
        return data


def _present(request, row):
    case = case_row(row)
    if case.patient_name:
        access.note(request, AccessKind.REVEALED, target=Patient(pk=row["patient_id"]))
    return case


@never_cache
@handles_patient_information
@client_read
@require_http_methods(["GET", "HEAD", "POST"])
def cases(request):
    if set(request.GET) - {"sort", "per_page", "queue"}:
        # Never reflect a name typed into an address or carry it into a link.
        return redirect("portal:cases")
    form = CaseFilter(request.POST if request.method == "POST" else request.GET)
    page = None
    chips = []
    query = ""
    reports = False
    table_label = "Cases"
    queue_field = form["queue"]
    no_results_title = "No cases in progress"
    no_results_body = "Cases appear here from receipt through the work before sign-out."
    if form.is_valid():
        queue = form.cleaned_data["queue"]
        queue_label = dict(QUEUES)[queue]
        if form.cleaned_data["remove_filter"]:
            queue_field = CaseFilter()["queue"]
        report_selector = REPORT_QUEUES.get(queue)
        reports = report_selector is not None
        columns = REPORT_COLUMNS if reports else COLUMNS
        grid = GridRequest.parse(form.cleaned_data, columns, "-collected")
        shown_private_grid(request, grid)
        if report_selector:
            table_label = "Reports not opened by me" if queue == UNOPENED else queue_label
            no_results_title = "No reports match these filters"
            no_results_body = "Open another queue or check your search."
            rows = report_selector(request.user, timezone.now())
            found = grid.page(report_rows(rows, grid.query), columns)
            page = presented_page(
                found, lambda rows: [_present(request, report_case_facts(row)) for row in rows]
            )
        else:
            if queue == ON_HOLD:
                no_results_title = "No cases on hold"
                no_results_body = (
                    "Cases appear here while a requisition problem holds any part of the case."
                )
            found = grid.page(case_rows(request.user, grid.query, queue), columns)
            page = presented_page(found, lambda rows: [_present(request, row) for row in rows])
        if queue:
            chips.append(
                {
                    "name": "queue",
                    "label": "Queue",
                    "value": queue_label,
                    "remove_form": "case-search" if grid.query else "",
                    "remove_url": request.path,
                }
            )
        if grid.query:
            if not reports:
                no_results_title = "No cases match this search"
                no_results_body = "Check the spelling or clear the filters."
            remove_url = reverse("portal:cases", query={"queue": queue}) if queue else request.path
            chips.append(
                {"name": "q", "label": "Search", "value": "Applied", "remove_url": remove_url}
            )
            # Keep a recognized search for paging, sorting or removing the queue. Never echo
            # an unrecognized name or reference, even when a valid queue makes the list empty.
            if page or (queue and case_rows(request.user, grid.query).exists()):
                query = grid.query
    # An empty list has no pager, so carry its validated size in the search form.
    size = form.cleaned_data.get("per_page")
    hidden = [form["per_page"].as_hidden()] if size and not page else []
    return render(
        request,
        "clients/portal/cases.html",
        {
            "page_title": "Cases",
            "page_obj": page,
            "reports": reports,
            "table_label": table_label,
            "inline_filters": [queue_field],
            "noun": "reports" if reports else "cases",
            "no_results_title": no_results_title,
            "no_results_body": no_results_body,
            "sort": form.cleaned_data.get("sort", "-collected"),
            "hidden": hidden,
            "q": query,
            "filter_form": {"errors": form.errors},
            "search_limit": form.fields["q"].max_length,
            "active_filters": chips,
        },
    )


@never_cache
@handles_patient_information
@client_read
@require_safe
def case(request, pk):
    try:
        row = case_rows(request.user).get(pk=pk)
    except Case.DoesNotExist as exc:
        raise Http404 from exc
    facts = _present(request, row)
    versions = signed_versions(request.user, pk)
    access.note(request, AccessKind.RECORD, target=Case(pk=pk, patient_id=row["patient_id"]))
    # Only these versions were visible in this snapshot, even if a sign-out commits while
    # the response is on its way to the access middleware.
    for version in versions:
        access.note(request, AccessKind.RECORD, target=ReportVersion(pk=version["pk"]))
    return render(
        request,
        "clients/portal/case.html",
        {
            "page_title": facts.number,
            "crumbs": [("Cases", reverse("portal:cases")), (facts.number, None)],
            "case": facts,
            "versions": versions,
            "has_addenda_links": any(version["addenda"] for version in versions),
            "has_amendments": any(version["shared_current"] for version in versions),
            "has_replacement_links": any(version["replaces_number"] for version in versions),
            "addenda_groups": [version for version in versions if len(version["addenda"]) > 1],
        },
    )


def _send(request, number, read, content_type, name, suffix):
    try:
        pk, data = read(request.user, number)
    except ReportVersion.DoesNotExist as exc:
        raise Http404 from exc
    except Damaged:
        logger.error("portal report %s failed verification", name)
        return HttpResponse(
            f"The laboratory could not verify this {name}. Contact the laboratory for a copy.",
            status=500,
            content_type="text/plain; charset=utf-8",
        )
    access.note(request, AccessKind.FILE, target=ReportVersion(pk=pk))
    return file_response(
        data, content_type=content_type, size=len(data), filename=f"{number}.{suffix}"
    )


@never_cache
@handles_patient_information
@client_read
@require_safe
def download(request, number):
    return _send(request, number, portal_pdf, "application/pdf", "PDF", "pdf")


@never_cache
@handles_patient_information
@client_read
@require_safe
def download_data(request, number):
    return _send(request, number, portal_data, CONTENT_TYPE, "file", "json")
