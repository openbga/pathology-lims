"""Supervisor review of monthly indicators and their patient-free supporting lists."""

import logging
from dataclasses import replace
from datetime import datetime

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.http import require_safe

from accounts.roles import require_role
from cases import dashboard, status
from cases.days import delay_cutoff, laboratory_date, laboratory_zone
from histology.models import slide_code
from reports.models import AmendmentCategory
from requisitions.models import DeficiencyReason
from requisitions.queues import HOLD_FILTERS

from . import quality
from .concurrency import one_reading, reading_account
from .dashboards import laboratory_time
from .forms import SearchFilter
from .ids import whole_number
from .lab_profile_views import case_delay_text
from .lists import list_response
from .models import Lab

logger = logging.getLogger(__name__)
DELAY = {"signed", "open"}
TITLES = {
    "signed": "First reports signed",
    "open": "Open cases",
    "deficiencies": "Requisition deficiencies",
    "slides": "Slides rejected",
    "amendments": "Amended reports",
    "findings": "Significant findings communicated",
}
LIST_TITLES = {
    ("signed", "all"): "First reports signed",
    ("signed", "delayed"): "First reports signed after the limit",
    ("open", "all"): "All open cases",
    ("open", "delayed"): "Open cases past the limit",
    ("deficiencies", "receipts"): "Cases received",
    ("deficiencies", "all"): "Deficiencies raised",
    ("deficiencies", "reason"): "Deficiencies by reason",
    ("slides", "all"): "Slides checked or rejected",
    ("slides", "rejected"): "Slides rejected",
    ("amendments", "all"): "Amended reports",
    ("amendments", "reason"): "Amended reports by reason",
    ("amendments", "originals"): "First reports for amendment rates",
    ("findings", "all"): "Significant findings flagged",
    ("findings", "communicated"): "Significant findings communicated",
    ("findings", "outstanding"): "Significant findings without a call",
}
REASON_GROUPS = {
    "deficiencies": (DeficiencyReason, "receipts", quality.per_hundred),
    "amendments": (AmendmentCategory, "originals", quality.per_thousand),
}
GRID_FIELDS = {"q", "sort", "per_page", "page"}
QUALITY = "Quality indicators"


def _instant(moment):
    return moment.isoformat().replace("+00:00", "Z")


def _count(metric, cohort, month, days, number, reason=None):
    params = {}
    if month.partial:
        params["at"] = _instant(month.end)
    if metric in DELAY:
        params["days"] = days
    if reason:
        params["reason"] = reason
    return {
        "count": number,
        "url": reverse("quality-records", args=[month.key, metric, cohort], query=params),
    }


def _label_count(link, nouns, when, month):
    count = link["count"]
    singular, plural = nouns
    link["label"] = f"{count} {singular if count == 1 else plural} {when} in {month.key}"


def _row(scope, month, metric, totals):
    row = {"month": month}
    for cohort, number in totals.items():
        if cohort not in {"reasons", "median_hours"}:
            row[cohort] = _count(metric, cohort, month, scope.days, number)
    if metric == "findings":
        row["median_hours"] = totals["median_hours"]
        nouns = ("flag", "flags")
        _label_count(row["all"], nouns, "raised", month)
        _label_count(row["communicated"], nouns, "with a call recorded", month)
        _label_count(row["outstanding"], nouns, "without a call recorded", month)
    elif metric in REASON_GROUPS:
        _, denominator, rate = REASON_GROUPS[metric]
        row["comparison"] = row[denominator]
        if metric == "amendments":
            _label_count(row["comparison"], ("first report", "first reports"), "signed", month)
            nouns, action = ("amended report", "amended reports"), "signed"
            row["no_reasons"] = "No amendments"
        else:
            _label_count(row["comparison"], ("case", "cases"), "received", month)
            nouns, action = ("deficiency", "deficiencies"), "raised"
            row["no_reasons"] = "No deficiencies"
        _label_count(row["all"], nouns, action, month)
        row["reasons"] = []
        for entry in totals["reasons"]:
            code, total = entry["code"], entry["total"]
            issues = _count(metric, "reason", month, scope.days, total, entry["reason_pk"])
            _label_count(issues, nouns, f"for {code}", month)
            row["reasons"].append(
                {
                    "code": code,
                    "name": entry["name"],
                    "issues": issues,
                    "rate": rate(total, totals[denominator]),
                }
            )
    elif metric != "open":
        numerator = "delayed" if metric == "signed" else "rejected"
        row["rate"] = quality.per_hundred(totals[numerator], totals["all"])
    return row


@transaction.non_atomic_requests
@login_required
@require_safe
def indicators(request):
    with one_reading():
        now = timezone.now()
        scope = quality.reading(reading_account(request), now)
        tables = []
        for metric, aggregate in (
            ("signed", quality.signed_counts),
            ("open", quality.open_counts),
            ("deficiencies", quality.deficiency_counts),
            ("slides", quality.slide_counts),
            ("amendments", quality.amendment_counts),
            ("findings", quality.finding_counts),
        ):
            if metric in DELAY and scope.days is None:
                continue
            table = {"key": metric, "title": TITLES[metric]}
            try:
                with transaction.atomic():
                    series = aggregate(scope)
            except DatabaseError as error:
                logger.error(
                    "quality.figure_failed figure=%s error=%s", metric, type(error).__name__
                )
                table["failed"] = True
            else:
                table["rows"] = [
                    _row(scope, month, metric, totals)
                    for month, totals in zip(scope.months, series, strict=True)
                ]
            tables.append(table)
        return render(
            request,
            "core/quality_indicators.html",
            {
                "page_title": QUALITY,
                "tables": tables,
                "toc": [(table["key"], table["title"]) for table in tables]
                + [("reading", "Reading the figures")],
                "calculated_at": now,
                "calculated_text": laboratory_time(now),
                "zone": laboratory_zone().key,
                "days": scope.days,
                "sealed": scope.sealed,
            },
        )


def _unavailable(request, *, stale=False, stage=False):
    return render(
        request,
        "core/quality_unavailable.html",
        {
            "page_title": "Delayed cases" if stage else QUALITY,
            "stale": stale,
            "stage": stage,
        },
        status=409 if stale else 400,
    )


def _valid_fields(query, allowed):
    return set(query) <= allowed | GRID_FIELDS and all(
        len(values) == 1 for _, values in query.lists()
    )


def _period(scope, key, query):
    """Keep an earlier month-to-date cutoff, including across a change of month."""
    period = next((month for month in scope.months if month.key == key), None)
    if period is None:
        return None
    if "at" not in query:
        return None if period.partial else period
    raw = query["at"]
    if not raw.endswith("Z"):
        return None
    try:
        end = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if _instant(end) != raw or not period.start <= end <= period.end:
        return None
    if not period.partial and end == period.end:
        return None
    return replace(period, end=end, day=laboratory_date(end), partial=True)


def _limit_changed(query, days):
    return days is None or query.get("days") != str(days)


@transaction.non_atomic_requests
@login_required
@require_safe
def records(request, month, metric, cohort):
    with one_reading():
        scope = quality.reading(reading_account(request), timezone.now())
        selection = {"at"}
        if metric in DELAY:
            selection.add("days")
        if cohort == "reason":
            selection.add("reason")
        title = LIST_TITLES.get((metric, cohort))
        if not title or not _valid_fields(request.GET, selection):
            return _unavailable(request)
        period = _period(scope, month, request.GET)
        if period is None:
            return _unavailable(request)
        if metric in DELAY and _limit_changed(request.GET, scope.days):
            return _unavailable(request, stale=True)
        reason = label = None
        if cohort == "reason":
            reason = whole_number(request.GET.get("reason"))
            if not reason or reason > 2**63 - 1:
                return _unavailable(request)
            reason_model, _, _ = REASON_GROUPS[metric]
            label = reason_model.objects.filter(pk=reason).values("code", "name").first()
            if label is None:
                return _unavailable(request)
        rows = quality.records(scope, period, metric, cohort, reason)
        kind = cohort if cohort in {"receipts", "originals"} else metric
        return _list(
            request,
            rows,
            title,
            kind,
            selection,
            period.day,
            month=period,
            reason_label=label,
            end_text=(
                period.end.astimezone(laboratory_zone()).strftime("%Y-%m-%d %H:%M:%S.%f %Z")
                if metric == "findings"
                else laboratory_time(period.end)
            ),
            days=scope.days if metric in DELAY else None,
            sealed=scope.sealed,
            return_url=reverse("quality-indicators", fragment=metric),
        )


@transaction.non_atomic_requests
@login_required
@require_safe
def delayed_cases(request, stage):
    with one_reading():
        reader = reading_account(request)
        require_role(reader, "supervisor")
        selection = {"days", "received_before"}
        if stage not in status.open_codes() or not _valid_fields(
            request.GET, selection | {"ahead"}
        ):
            return _unavailable(request, stage=True)
        lab = Lab.objects.filter(pk=1).first()
        days = getattr(lab, "case_delay_days", None)
        today = laboratory_date(timezone.now())
        if _limit_changed(request.GET, days):
            return _unavailable(request, stage=True, stale=True)
        before = delay_cutoff(today, days)
        if request.GET.get("received_before") != before.isoformat():
            return _unavailable(request, stage=True, stale=True)
        return _list(
            request,
            dashboard.delayed_rows(reader, stage, before),
            "Delayed cases",
            "stage",
            selection,
            today,
            stage=status.label_of(stage),
            limit=case_delay_text(lab),
            before=before,
            return_url=reverse(
                "dashboard", query={"role": "supervisor"}, fragment="figure-work_by_stage"
            ),
        )


def _list(request, rows, title, kind, selection, day, **context):
    """Keep the fixed cohort on Apply and Clear all as well as sort and paging."""
    params = {key: value for key, value in request.GET.items() if key in selection}
    clear_url = request.path + ("?" + urlencode(params) if params else "")
    hidden = forms.Form(request.GET)
    for key in (*params, "sort", "per_page"):
        if key in request.GET:
            hidden.fields[key] = forms.CharField(widget=forms.HiddenInput)
    columns = {"number": "case_number"}
    filters = {"form_class": SearchFilter, "search_fields": ("case_number",)}
    noun = "cases"
    report_rows = kind in {"amendments", "originals"}
    placeholder, filter_label = "Case number", "Filter by case number"
    if kind == "slides":
        columns.update(checked="checked", rejected="rejected", event="event")
        default_sort, noun = "-event", "slides"
    elif kind == "deficiencies":
        columns.update(raised="raised_at", reason="reason_name")
        default_sort, noun = "-raised", "deficiencies"
    elif kind == "findings":
        columns.update(flagged="recorded_at", call="first_call")
        default_sort, noun = "-flagged", "flags"
    elif report_rows:
        columns.update(version="version_number", signed="signed_at")
        if kind == "amendments":
            columns["reason"] = "reason_name"
        filters["search_fields"] = ("case_number", "version_number")
        placeholder, filter_label = "Case or report number", "Filter by case or report number"
        default_sort, noun = "-signed", "reports"
    else:
        columns["received"] = "received_at"
        default_sort = "-received" if kind == "receipts" else "received"
        if kind == "signed":
            columns["signed"] = "signed_at"
            default_sort = "-signed"
        elif kind == "stage":
            filters = {**HOLD_FILTERS, "inline": ("ahead",)}
    with timezone.override(laboratory_zone()):
        return list_response(
            request,
            queryset=rows,
            columns=columns,
            default_sort=default_sort,
            template="core/quality_records.html",
            title=title,
            placeholder=placeholder,
            present=lambda page: _present(page, kind, day),
            extra={
                "kind": kind,
                "report_rows": report_rows,
                "filter_label": filter_label,
                "grid": f"quality.{kind}",
                "noun": noun,
                "hidden": hidden.hidden_fields(),
                "clear_url": clear_url,
                "zone": laboratory_zone().key,
                **context,
            },
            **filters,
        )


def _present(rows, kind, day):
    result = []
    for row in rows:
        if kind in {"open", "signed", "stage"}:
            snapshot = laboratory_date(row["signed_at"]) if kind == "signed" else day
            row["age"] = (snapshot - laboratory_date(row["received_at"])).days
        elif kind == "findings":
            # Django's date filter omits the zone in a repeated local hour.
            row["flagged_text"] = laboratory_time(row["recorded_at"])
            row["first_call_text"] = laboratory_time(row["first_call"])
        elif kind == "slides":
            row["slide"] = slide_code(
                row.pop("part__designator"), row.pop("block__number"), row.pop("number")
            )
        result.append(row)
    return result
