"""The portal's Cases list, one case and its signed PDFs. Searches travel by POST only."""

import logging

from django import forms
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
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
from reports.models import ReportVersion
from reports.selectors import Damaged, portal_pdf

from .portal import client_read
from .portal_cases import case_row, case_rows, signed_versions

logger = logging.getLogger(__name__)

COLUMNS = {
    "number": ("case_type__prefix", "year", "sequence"),
    "patient": ("patient__family_name", "patient__given_names"),
    "reference": "submitter_reference",
    "collected": "collected_on",
}


class CaseFilter(MessagesOnly, SearchFilter):
    patient_information_fields = ("q",)
    page = forms.IntegerField(required=False, min_value=1, max_value=2**63 - 1)
    per_page = forms.TypedChoiceField(
        required=False, choices=[(size, size) for size in PAGE_SIZES], coerce=int
    )
    sort = forms.CharField(required=False, max_length=32)
    current_sort = forms.CharField(required=False, max_length=32)

    def clean(self):
        data = super().clean()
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
    if set(request.GET) - {"sort", "per_page"}:
        # Never reflect a name typed into an address or carry it into a link.
        return redirect("portal:cases")
    form = CaseFilter(request.POST if request.method == "POST" else request.GET)
    page = None
    chips = []
    query = ""
    if form.is_valid():
        grid = GridRequest.parse(form.cleaned_data, COLUMNS, "-collected")
        shown_private_grid(request, grid)
        found = grid.page(case_rows(request.user, grid.query), COLUMNS)
        page = presented_page(found, lambda rows: [_present(request, row) for row in rows])
        if grid.query:
            chips.append(
                {"name": "q", "label": "Search", "value": "Applied", "remove_url": request.path}
            )
            # The search is needed only to re-post the matching list for sorting or paging.
            # A typo, unrelated name or invalid value never travels back with an empty result.
            if page:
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
        },
    )


@never_cache
@handles_patient_information
@client_read
@require_safe
def download(request, number):
    try:
        pk, data = portal_pdf(request.user, number)
    except ReportVersion.DoesNotExist as exc:
        raise Http404 from exc
    except Damaged:
        logger.error("portal report PDF failed verification")
        return HttpResponse(
            "The laboratory could not verify this PDF. Contact the laboratory for a copy.",
            status=500,
            content_type="text/plain; charset=utf-8",
        )
    access.note(request, AccessKind.FILE, target=ReportVersion(pk=pk))
    return file_response(
        data, content_type="application/pdf", size=len(data), filename=f"{number}.pdf"
    )
