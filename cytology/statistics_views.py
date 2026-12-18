"""The annual comparison and a fresh download of the same counts."""

import csv
import unicodedata

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse, HttpResponseBadRequest, QueryDict
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from cases.days import laboratory_date
from core.concurrency import one_reading, reading_account
from core.lab_profile_views import menu_reading

from .permissions import can_correlate
from .statistics import UnavailableStatisticsYear, statistics_for
from .statistics_forms import StatisticsYearForm

TITLE = "Annual cytology statistics"
PAGE = "cytology:statistics"
CSV = "cytology:statistics-csv"
_TEXT_PREFIX = "Text "
CSV_FIELDS = (
    "year",
    "zone",
    "start",
    "end_exclusive",
    "calculated_at",
    "partial",
    "demonstration",
    "measure",
    "code",
    "label",
    "screener",
    "screener_count",
    "laboratory_count",
)


def _read(request):
    reader = reading_account(request)
    if not can_correlate(reader):
        raise PermissionDenied
    now = timezone.now()
    current_year = laboratory_date(now).year
    form = StatisticsYearForm(request.GET, current_year=current_year)
    year = form.selected_year()
    reading = None
    if year is not None:
        try:
            reading = statistics_for(reader, year, now)
        except UnavailableStatisticsYear as error:
            if not form.is_bound:
                form = StatisticsYearForm(QueryDict(f"year={year:04d}"), current_year=current_year)
            form.add_error("year", str(error))
    return reader, form, reading


@transaction.non_atomic_requests
@require_safe
@login_required
def statistics_page(request):
    with one_reading():
        reader, form, reading = _read(request)
        return render(
            request,
            "cytology/statistics.html",
            {
                **menu_reading(request, reader),
                "page_title": TITLE,
                "crumbs": [(TITLE, None)],
                "form": form,
                "reading": reading,
                "page_url": reverse(PAGE),
                "download_url": (
                    reverse(CSV, query={"year": f"{reading.year:04d}"}) if reading else ""
                ),
            },
            status=200 if reading else 400,
        )


def _spreadsheet_text(value):
    """Guard the normalized leading characters while preserving the original cell text."""
    # Escape the marker itself so that literal and protected text stay distinct.
    if value.startswith(_TEXT_PREFIX):
        return f"{_TEXT_PREFIX}{value}"
    for char in unicodedata.normalize("NFKC", value):
        if char in "=+-@\t\r\n":
            return f"{_TEXT_PREFIX}{value}"
        if not (char.isspace() or unicodedata.category(char) in {"Cc", "Cf"}):
            break
    return value


@transaction.non_atomic_requests
@require_safe
@login_required
def statistics_csv(request):
    with one_reading():
        _, form, reading = _read(request)
    if reading is None:
        return HttpResponseBadRequest(
            " ".join(error for field in form.errors.values() for error in field),
            content_type="text/plain; charset=utf-8",
        )

    year = f"{reading.year:04d}"
    response = HttpResponse(
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="cytology-statistics-{year}.csv"'},
    )
    writer = csv.writer(response, quoting=csv.QUOTE_ALL)
    writer.writerow(CSV_FIELDS)
    period = (
        year,
        _spreadsheet_text(reading.zone),
        reading.start.isoformat(),
        reading.end_exclusive.isoformat(),
        reading.calculated_at.isoformat(),
        str(reading.partial).lower(),
        str(reading.demonstration).lower(),
    )
    for row in reading.rows:
        writer.writerow(
            (
                *period,
                _spreadsheet_text(row.measure),
                _spreadsheet_text(row.code),
                _spreadsheet_text(row.label),
                _spreadsheet_text(row.screener),
                row.screener_count,
                row.laboratory_count,
            )
        )
    return response
