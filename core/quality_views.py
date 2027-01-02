"""Supervisor review of monthly indicators and their patient-free supporting lists."""

import json
import logging
from dataclasses import replace
from datetime import datetime

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.signing import BadSignature, Signer
from django.db import DatabaseError, transaction
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.http import urlencode
from django.views.decorators.http import require_safe

from accounts.models import User
from accounts.roles import require_role
from cases import dashboard, status
from cases.days import delay_cutoff, laboratory_date, laboratory_zone
from cases.stages import SPENT
from histology.models import slide_code
from intraoperative import quality as intraoperative_quality
from reports.models import AmendmentCategory
from requisitions.models import DeficiencyReason
from requisitions.queues import HOLD_FILTERS
from signout.models import agreement_text
from signout.second_review import part_letters

from . import quality
from .concurrency import one_reading, reading_account
from .dashboards import laboratory_time
from .forms import SearchFilter
from .ids import whole_number
from .lab_profile_views import case_delay_text
from .lists import list_response
from .lookups import staff_label
from .models import Lab

logger = logging.getLogger(__name__)
DELAY = {"signed", "open"}
INTRAOPERATIVE_TIMING = "intraoperative-timing"
INTRAOPERATIVE_OUTCOMES = "intraoperative-outcomes"
INTRAOPERATIVE = {
    INTRAOPERATIVE_TIMING: intraoperative_quality.TIMING_COHORTS,
    INTRAOPERATIVE_OUTCOMES: intraoperative_quality.OUTCOME_COHORTS,
}
TURNAROUND = "turnaround"
TURNAROUND_COLUMNS = {
    "all": "With a target",
    "within": "Within target",
    "outside": "Past target",
    "untargeted": "No target",
}
STAGES = "stages"
STAGE_COLUMNS = {"timed": "Timed", "untimed": "Not timed"}
SECOND_REVIEWS = "second-reviews"
SECOND_REVIEW_COLUMNS = {
    "all": "Replies",
    "agreement": "Agreement",
    "minor": "Minor",
    "major": "Major",
    "opinion-only": "Opinion only",
    "not-recorded": "Not recorded",
}
INTRAOPERATIVE_HEADERS = {
    INTRAOPERATIVE_TIMING: ("All", "Reported", "Pending", "Within target"),
    INTRAOPERATIVE_OUTCOMES: ("Agreement", "Deferred", "Minor", "Major", "Pending"),
}
TITLES = {
    "signed": "First reports signed",
    "open": "Open cases",
    TURNAROUND: "Turnaround within target",
    "deficiencies": "Requisition deficiencies",
    "slides": "Slides rejected",
    "amendments": "Amended reports",
    "findings": "Significant findings communicated",
    SECOND_REVIEWS: "Second review agreement",
    INTRAOPERATIVE_TIMING: "Intraoperative reporting time",
    INTRAOPERATIVE_OUTCOMES: "Intraoperative correlation outcomes",
}
LIST_TITLES = {
    ("signed", "all"): "First reports signed",
    ("signed", "delayed"): "First reports signed after the limit",
    ("open", "all"): "All open cases",
    ("open", "delayed"): "Open cases past the limit",
    (TURNAROUND, "all"): "First reports with a turnaround target",
    (TURNAROUND, "within"): "First reports signed within target",
    (TURNAROUND, "outside"): "First reports signed past target",
    (TURNAROUND, "untargeted"): "First reports without a turnaround target",
    (STAGES, "timed"): "First reports with stage times",
    (STAGES, "untimed"): "First reports without stage times",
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
    (SECOND_REVIEWS, "all"): "Second review replies",
    (SECOND_REVIEWS, "agreement"): "Second reviews with agreement",
    (SECOND_REVIEWS, "minor"): "Second reviews with a minor discrepancy",
    (SECOND_REVIEWS, "major"): "Second reviews with a major discrepancy",
    (SECOND_REVIEWS, "opinion-only"): "Second reviews with an opinion only",
    (SECOND_REVIEWS, "not-recorded"): "Second review replies without an answer",
    (INTRAOPERATIVE_TIMING, "all"): "Intraoperative consultations received",
    (INTRAOPERATIVE_TIMING, "reported"): "Intraoperative consultations reported",
    (INTRAOPERATIVE_TIMING, "awaiting-report"): "Intraoperative consultations awaiting a report",
    (INTRAOPERATIVE_TIMING, "within"): "Intraoperative consultations reported within target",
    (INTRAOPERATIVE_OUTCOMES, "agreement"): "Intraoperative consultations with agreement",
    (INTRAOPERATIVE_OUTCOMES, "deferred"): "Intraoperative consultations with deferred correlation",
    (INTRAOPERATIVE_OUTCOMES, "minor"): "Intraoperative consultations with minor discrepancy",
    (INTRAOPERATIVE_OUTCOMES, "major"): "Intraoperative consultations with major discrepancy",
    (
        INTRAOPERATIVE_OUTCOMES,
        "awaiting-correlation",
    ): "Intraoperative consultations awaiting signed correlation",
}
TURNAROUND_BREAKDOWN = "Turnaround by case type and pathologist"
BREAKDOWN_TITLES = {"case_type": "By case type", "pathologist": "By pathologist"}
STAGE_TITLES = {
    "case_type": "Time in each stage by case type",
    "pathologist": "Time in each stage by pathologist",
}
BREAKDOWN_COLUMNS = {"case_type": "Case type", "pathologist": "Pathologist"}
REASON_GROUPS = {
    "deficiencies": (DeficiencyReason, "receipts", quality.per_hundred),
    "amendments": (AmendmentCategory, "originals", quality.per_thousand),
}
GRID_FIELDS = {"q", "sort", "per_page", "page"}
QUALITY = "Quality indicators"


def _instant(moment):
    return moment.isoformat().replace("+00:00", "Z")


def _reading_signer(month, metric, cohort, params):
    selection = [
        laboratory_zone().key,
        month.key,
        metric,
        cohort,
        params["at"],
        str(params.get("minutes", "")),
    ]
    return Signer(salt="quality.intraoperative." + json.dumps(selection), sep=".")


def _fingerprint(signer, tally):
    return signer.signature(f"{tally.total}/{tally.checksum}")


def _count(
    metric,
    cohort,
    month,
    days,
    number,
    reason=None,
    *,
    cutoff=None,
    minutes=None,
    targets=None,
    group=None,
):
    params = {}
    if cutoff is not None:
        params["at"] = _instant(cutoff)
    elif month.partial:
        params["at"] = _instant(month.end)
    if metric == INTRAOPERATIVE_TIMING:
        params["minutes"] = minutes
    if metric in INTRAOPERATIVE:
        # Sign the opaque fingerprint too, so an edited link is distinguishable
        # from an intact one whose underlying records have changed.
        signer = _reading_signer(month, metric, cohort, params)
        params["reading"] = signer.sign(_fingerprint(signer, number))
        number = number.total
    if metric in DELAY:
        params["days"] = days
    if metric == TURNAROUND:
        params["targets"] = targets
    params.update(group or {})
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
            row[cohort] = _count(
                metric,
                cohort,
                month,
                scope.days,
                number,
                cutoff=scope.months[0].end if metric in INTRAOPERATIVE else None,
                minutes=scope.minutes,
                targets=scope.turnaround.version,
            )
    if metric == TURNAROUND:
        row["cells"] = [row[cohort] for cohort in TURNAROUND_COLUMNS]
        for cohort, heading in TURNAROUND_COLUMNS.items():
            row[cohort]["label"] = f"{row[cohort]['count']} · {heading} · {month.key}"
        row["rate"] = quality.per_hundred(totals["within"], totals["all"])
        row["breakdown_url"] = reverse("quality-turnaround", args=[month.key])
    elif metric == SECOND_REVIEWS:
        row["cells"] = [row[cohort] for cohort in SECOND_REVIEW_COLUMNS]
        for cohort, heading in SECOND_REVIEW_COLUMNS.items():
            row[cohort]["label"] = f"{row[cohort]['count']} · {heading} · {month.key}"
        # Only the replies that compared a diagnosis.
        compared = totals["agreement"] + totals["minor"] + totals["major"]
        row["rate"] = quality.per_hundred(totals["agreement"], compared)
    elif metric in INTRAOPERATIVE:
        row["cells"] = [row[cohort] for cohort in INTRAOPERATIVE[metric]]
        for cohort, heading in INTRAOPERATIVE[metric].items():
            link = row[cohort]
            link["label"] = f"{link['count']} · {heading} · {month.key}"
        if metric == INTRAOPERATIVE_TIMING:
            row["rate"] = quality.per_hundred(row["within"]["count"], row["all"]["count"])
    elif metric == "findings":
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
            (TURNAROUND, quality.turnaround_counts),
            ("deficiencies", quality.deficiency_counts),
            ("slides", quality.slide_counts),
            ("amendments", quality.amendment_counts),
            ("findings", quality.finding_counts),
            (SECOND_REVIEWS, quality.reply_counts),
            (INTRAOPERATIVE_TIMING, intraoperative_quality.timing_counts),
            (INTRAOPERATIVE_OUTCOMES, intraoperative_quality.outcome_counts),
        ):
            if metric in DELAY and scope.days is None:
                continue
            if metric == TURNAROUND and not scope.turnaround.configured:
                continue
            if metric == INTRAOPERATIVE_TIMING and scope.minutes is None:
                continue
            table = {"key": metric, "title": TITLES[metric]}
            if metric in INTRAOPERATIVE:
                table["columns"] = INTRAOPERATIVE_HEADERS[metric]
            elif metric == TURNAROUND:
                table["columns"] = TURNAROUND_COLUMNS.values()
            elif metric == SECOND_REVIEWS:
                table["columns"] = SECOND_REVIEW_COLUMNS.values()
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
                "minutes": scope.minutes,
                "sealed": scope.sealed,
            },
        )


def _group_name(by, fields):
    if by == "case_type":
        return f"{fields['code']} · {fields['name']}"
    return staff_label(User(**{key: fields[key] for key in quality.BREAKDOWNS[by][1]}))


def _breakdown_row(scope, month, totals, name, group=None):
    cells = []
    for cohort, heading in TURNAROUND_COLUMNS.items():
        cell = _count(
            TURNAROUND,
            cohort,
            month,
            None,
            totals[cohort],
            targets=scope.turnaround.version,
            group=group,
        )
        cells.append({**cell, "label": f"{cell['count']} · {heading} · {name} · {month.key}"})
    return {
        "name": name,
        "group": group and next(iter(group.values())),
        "cells": cells,
        "rate": quality.per_hundred(totals["within"], totals["all"]),
        "median_days": totals["median_days"],
    }


def _elapsed(time):
    """A stage's time as the tables show it, to the unit that matters: "3 d 4 h", "5 h 20 min",
    "12 min". None when the case, or every case of a row, never entered the stage."""
    if time is None:
        return None
    minutes = int(time.total_seconds() // 60)
    days, hours, minutes = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return f"{days} d {hours} h"
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def _stage_row(month, figures, name, group=None):
    cells = []
    for cohort, heading in STAGE_COLUMNS.items():
        cell = _count(STAGES, cohort, month, None, figures[cohort], group=group)
        cells.append({**cell, "label": f"{cell['count']} · {heading} · {name} · {month.key}"})
    return {"name": name, "cells": cells, "times": [_elapsed(figures[key]) for key in SPENT]}


@transaction.non_atomic_requests
@login_required
@require_safe
def turnaround(request, month):
    """One month of Turnaround within target by case type and by the pathologist who signed."""
    with one_reading():
        now = timezone.now()
        scope = quality.reading(reading_account(request), now)
        index = next((i for i, period in enumerate(scope.months) if period.key == month), None)
        if index is None:
            return _unavailable(request)
        if not scope.turnaround.configured:
            return _unavailable(request, stale=True, targets=True)
        period = scope.months[index]
        (totals,) = quality.turnaround_breakdown(scope, period)
        total = _breakdown_row(scope, period, totals, "All")
        tables = [
            {
                "key": by,
                "title": title,
                "column": BREAKDOWN_COLUMNS[by],
                "rows": [
                    _breakdown_row(
                        scope, period, row, _group_name(by, row), group={by: row["group"]}
                    )
                    for row in quality.turnaround_breakdown(scope, period, by)
                ],
                "total": total,
            }
            for by, title in BREAKDOWN_TITLES.items()
        ]
        spent = quality.stage_breakdown(scope, period)
        stages = [
            {
                "key": f"{STAGES}-{by}",
                "title": title,
                "column": BREAKDOWN_COLUMNS[by],
                # The same first signings and groups as the table above, from one reading.
                "rows": [
                    _stage_row(period, spent[by][row["group"]], row["name"], {by: row["group"]})
                    for row in table["rows"]
                ],
                "total": _stage_row(period, spent[by][None], "All"),
            }
            for table, (by, title) in zip(tables, STAGE_TITLES.items(), strict=True)
        ]
        return render(
            request,
            "core/quality_turnaround.html",
            {
                "page_title": TURNAROUND_BREAKDOWN,
                "tables": tables,
                "columns": TURNAROUND_COLUMNS.values(),
                "stages": stages,
                "stage_columns": [*STAGE_COLUMNS.values(), *SPENT.values()],
                "month": period,
                "earlier": scope.months[index + 1].key if index + 1 < len(scope.months) else None,
                "later": scope.months[index - 1].key if index else None,
                "calculated_at": now,
                "calculated_text": laboratory_time(now),
                "zone": laboratory_zone().key,
                "sealed": scope.sealed,
                "return_url": reverse("quality-indicators", fragment=TURNAROUND),
            },
        )


def _unavailable(request, *, stale=False, stage=False, intraoperative=False, targets=False):
    return render(
        request,
        "core/quality_unavailable.html",
        {
            "page_title": "Delayed cases" if stage else QUALITY,
            "stale": stale,
            "stage": stage,
            "intraoperative": intraoperative,
            "targets": targets,
        },
        status=409 if stale else 400,
    )


def _valid_fields(query, allowed):
    return set(query) <= allowed | GRID_FIELDS and all(
        len(values) == 1 for _, values in query.lists()
    )


def _link_instant(raw):
    if not raw.endswith("Z"):
        return None
    try:
        instant = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return instant if _instant(instant) == raw else None


def _period(scope, key, query):
    """Keep an earlier month-to-date cutoff, including across a change of month."""
    period = next((month for month in scope.months if month.key == key), None)
    if period is None:
        return None
    if "at" not in query:
        return None if period.partial else period
    end = _link_instant(query["at"])
    if end is None or not period.start <= end <= period.end:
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
        if metric == TURNAROUND:
            selection.add("targets")
        if metric in {TURNAROUND, STAGES}:
            selection.update(quality.BREAKDOWNS)
        if metric in INTRAOPERATIVE:
            selection.add("reading")
        if metric == INTRAOPERATIVE_TIMING:
            selection.add("minutes")
        if cohort == "reason":
            selection.add("reason")
        title = LIST_TITLES.get((metric, cohort))
        if not title or not _valid_fields(request.GET, selection):
            return _unavailable(request)
        if metric in INTRAOPERATIVE:
            return _intraoperative_records(request, scope, month, metric, cohort, title, selection)
        period = _period(scope, month, request.GET)
        if period is None:
            return _unavailable(request)
        if metric in DELAY and _limit_changed(request.GET, scope.days):
            return _unavailable(request, stale=True)
        if metric == TURNAROUND and not (
            scope.turnaround.configured and request.GET.get("targets") == scope.turnaround.version
        ):
            return _unavailable(request, stale=True, targets=True)
        reason = label = None
        if cohort == "reason":
            reason = whole_number(request.GET.get("reason"))
            if not reason or reason > 2**63 - 1:
                return _unavailable(request)
            reason_model, _, _ = REASON_GROUPS[metric]
            label = reason_model.objects.filter(pk=reason).values("code", "name").first()
            if label is None:
                return _unavailable(request)
        group = group_text = None
        return_url = reverse("quality-indicators", fragment=metric)
        if metric == STAGES:
            return_url = reverse(
                "quality-turnaround", args=[period.key], fragment=f"{STAGES}-case_type"
            )
        for by in quality.BREAKDOWNS:
            if by not in request.GET:
                continue
            pk = whole_number(request.GET[by])
            fields = quality.breakdown_fields(by, pk) if pk and pk <= 2**63 - 1 else None
            if group or fields is None:
                return _unavailable(request)
            group = (by, pk)
            group_text = f"{BREAKDOWN_COLUMNS[by]}: {_group_name(by, fields)}"
            fragment = f"{STAGES}-{by}" if metric == STAGES else by
            return_url = reverse("quality-turnaround", args=[period.key], fragment=fragment)
        rows = quality.records(scope, period, metric, cohort, reason, group)
        kind = cohort if cohort in {"receipts", "originals"} else metric
        return _list(
            request,
            rows,
            title,
            kind,
            selection,
            period.day,
            targets=scope.turnaround,
            month=period,
            reason_label=label,
            group_text=group_text,
            return_label=TURNAROUND_BREAKDOWN if group or metric == STAGES else QUALITY,
            end_text=(
                period.end.astimezone(laboratory_zone()).strftime("%Y-%m-%d %H:%M:%S.%f %Z")
                if metric == "findings"
                else laboratory_time(period.end)
            ),
            days=scope.days if metric in DELAY else None,
            sealed=scope.sealed,
            return_url=return_url,
        )


def _intraoperative_records(request, scope, month, metric, cohort, title, selection):
    period = next((period for period in scope.months if period.key == month), None)
    cutoff = _link_instant(request.GET.get("at", ""))
    if period is None or cutoff is None or not period.start <= cutoff <= scope.months[0].end:
        return _unavailable(request)
    signer = _reading_signer(period, metric, cohort, request.GET)
    try:
        original = signer.unsign(request.GET.get("reading", ""))
    except BadSignature:
        return _unavailable(request)
    if metric == INTRAOPERATIVE_TIMING and (
        scope.minutes is None or request.GET.get("minutes") != str(scope.minutes)
    ):
        return _unavailable(request, stale=True, intraoperative=True)
    period = replace(period, end=min(period.end, cutoff))
    rows = intraoperative_quality.records(scope, period, cutoff, cohort)
    current = _fingerprint(signer, intraoperative_quality.tally(rows))
    return _list(
        request,
        rows,
        title,
        "intraoperative",
        selection,
        period.day,
        month=period,
        reading_changed=not constant_time_compare(original, current),
        cutoff=cutoff,
        cutoff_text=_local_instant(cutoff),
        minutes=scope.minutes if metric == INTRAOPERATIVE_TIMING else None,
        return_label=QUALITY,
        sealed=scope.sealed,
        return_url=reverse("quality-indicators", fragment=metric),
    )


def _local_instant(moment):
    local = moment.astimezone(laboratory_zone())
    return local.strftime(
        "%Y-%m-%d %H:%M:%S.%f %Z" if local.microsecond else "%Y-%m-%d %H:%M:%S %Z"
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


def _list(request, rows, title, kind, selection, day, targets=None, **context):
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
    elif kind == SECOND_REVIEWS:
        columns.update(type=("type_code", "case_number"), replied="replied_at")
        default_sort, noun = "-replied", "replies"
    elif kind == "intraoperative":
        columns.update(received="received_at", reported="reported_at")
        default_sort, noun = "-received", "consultations"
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
        if kind in {"signed", TURNAROUND, STAGES}:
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
            present=lambda page: _present(page, kind, day, targets),
            extra={
                "kind": kind,
                "report_rows": report_rows,
                "filter_label": filter_label,
                "grid": f"quality.{kind}",
                "noun": noun,
                "hidden": hidden.hidden_fields(),
                "stage_columns": SPENT,
                "clear_url": clear_url,
                "zone": laboratory_zone().key,
                **context,
            },
            **filters,
        )


def _present(rows, kind, day, targets):
    result = []
    if kind == SECOND_REVIEWS:
        rows = list(rows)
        letters = part_letters([row["review_id"] for row in rows])
    for row in rows:
        if kind in {"open", "signed", "stage"}:
            snapshot = laboratory_date(row["signed_at"]) if kind == "signed" else day
            row["age"] = (snapshot - laboratory_date(row["received_at"])).days
        elif kind == TURNAROUND:
            row["due"], row["target"] = targets.due(
                row["case_type_id"], row["priority_id"], row["received_at"], row["collected_on"]
            )
        elif kind == STAGES:
            row["times"] = [_elapsed(row.pop(key)) for key in SPENT]
        elif kind == SECOND_REVIEWS:
            row["parts"] = letters[row.pop("review_id")]
            row["agreement"] = agreement_text(row["agreement"])
        elif kind == "findings":
            # Django's date filter omits the zone in a repeated local hour.
            row["flagged_text"] = laboratory_time(row["recorded_at"])
            row["first_call_text"] = laboratory_time(row["first_call"])
        elif kind == "intraoperative":
            row["received_text"] = _local_instant(row["received_at"])
            row["reported_text"] = _local_instant(row["reported_at"]) if row["reported_at"] else ""
            outcome = row["outcome"] or "awaiting-correlation"
            row["outcome_label"] = intraoperative_quality.OUTCOME_COHORTS[outcome]
        elif kind == "slides":
            row["slide"] = slide_code(
                row.pop("part__designator"), row.pop("block__number"), row.pop("number")
            )
        result.append(row)
    return result
