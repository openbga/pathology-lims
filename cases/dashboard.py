"""The cases' figures on the dashboards (core.dashboards): the Laboratory supervisor's Work in
progress by stage, and Accessioning and client services' open cases without a requisition file or
without an ordering clinician, and Billing's open cases without a bill-to party (docs/roadmap.md,
"Laboratory supervisor's dashboard", "Accessioning and client services dashboard" and "Bill-to and
coverage details on a case").

Each counts the open cases (cases.selectors.open_cases) through the case list's own filters
(cases.views.LIST_FILTERS) with the parameters of the link it opens, so a figure and the list it
opens count the same cases. Work in progress by stage adds an Overdue / Due today column
(cases.turnaround) once the laboratory has set its working week and a target. Counts, case numbers
and times only: no patient.
"""

from django.db.models import Count, F, Min, Q
from django.urls import reverse

from accounts.roles import require_role
from catalog.selectors import ahead_of_default
from core.dashboards import DUE_STATES, STAGES, WORK, Figure, figure_url, register

from .days import day_start, delay_cutoff, laboratory_date
from .turnaround import figure_due

OPEN_CASES = {"status": "open"}
WITHOUT_FILES = {**OPEN_CASES, "files": "none"}
WITHOUT_CLINICIAN = {**OPEN_CASES, "clinician": "none"}
WITHOUT_BILL_TO = {**OPEN_CASES, "bill_to": "none"}


def _filtered_cases(reader, params):
    from core.lists import filtered_rows

    from .models import Case
    from .selectors import open_cases
    from .views import LIST_FILTERS

    cases = Case.objects.filter(pk__in=open_cases(reader))
    return filtered_rows(cases, params, **LIST_FILTERS)


def _cases(params):
    return lambda reading: _filtered_cases(reading.reader, params)


def _stages(reader):
    from .status import status_expression

    return _filtered_cases(reader, OPEN_CASES).annotate(stage=status_expression())


def _late(before):
    return Q(received_at__lt=day_start(before))


def delayed_rows(reader, stage, before):
    """Live Cases by stage, with only the case number, demo mark and receipt time."""
    require_role(reader, "supervisor")
    return (
        _stages(reader)
        .filter(_late(before), stage=stage)
        .values(
            "received_at",
            case_pk=F("pk"),
            case_number=F("number"),
            demonstration=F("is_demonstration"),
        )
    )


def _case_delay(reading):
    from core.lab_profile_views import case_delay_text

    return case_delay_text(reading.lab)


def _by_stage(reading):
    """One aggregate over the open stages, including the delayed subset when configured."""
    from .status import open_stages

    days = getattr(reading.lab, "case_delay_days", None)
    ahead = ahead_of_default("priority")
    totals = {
        "count": Count("pk"),
        "ahead": Count("pk", filter=ahead),
        "oldest": Min("received_at"),
        "demonstration": Count("pk", filter=Q(is_demonstration=True)),
    }
    # Overdue and due today, once the laboratory has set its working week and a target.
    due = {state: figure_due(reading, state) for state, _ in DUE_STATES}
    due = due if all(condition is not None for condition in due.values()) else {}
    for state, condition in due.items():
        totals[state] = Count("pk", filter=condition)
    if days:
        before = delay_cutoff(laboratory_date(reading.now), days)
        late = _late(before)
        totals.update(
            delayed=Count("pk", filter=late),
            delayed_ahead=Count("pk", filter=late & ahead),
            delayed_oldest=Min("received_at", filter=late),
            delayed_demo=Count("pk", filter=late & Q(is_demonstration=True)),
        )
    grouped = _stages(reading.reader).order_by().values("stage").annotate(**totals)
    values = {row["stage"]: row for row in grouped}
    figure = FIGURES["work_by_stage"]
    table = []
    for stage in open_stages():
        counts = values.get(stage.code, {})
        row = {
            "code": stage.code,
            "label": stage.label,
            "count": counts.get("count", 0),
            "ahead": counts.get("ahead", 0),
            "oldest": counts.get("oldest"),
            "demonstration": counts.get("demonstration", 0),
            "url": figure_url(figure, {"status": stage.code}),
            "ahead_url": figure_url(figure, {"status": stage.code, "ahead": "yes"}),
            "due": [
                {
                    "state": state,
                    "label": label,
                    "count": counts.get(state, 0),
                    "url": figure_url(figure, {"status": stage.code, "due": state}),
                }
                for state, label in DUE_STATES
                if state in due
            ],
        }
        if days:
            params = {"received_before": before.isoformat(), "days": days}
            row.update(
                delayed=counts.get("delayed", 0),
                delayed_ahead=counts.get("delayed_ahead", 0),
                delayed_oldest=counts.get("delayed_oldest"),
                delayed_demo=counts.get("delayed_demo", 0),
                delayed_url=reverse("cases-delayed", args=[stage.code], query=params),
            )
        table.append(row)
    return {"count": sum(row["count"] for row in table), "rows": table, "due_columns": bool(due)}


FIGURES = {
    "work_by_stage": Figure(
        key="work_by_stage",
        label="Work in progress by stage",
        roles=("supervisor",),
        section=WORK,
        area="cases",
        icon="journal-text",
        unit="case",
        definition="Open cases (every status before sign-out) by their status: the cases, how "
        "many are ahead of the default priority, and the oldest by when the case was received. "
        "Each status opens the case list with that status. Delayed cases are the subset "
        "received more calendar days ago than the case delay limit, including cases on hold. "
        "The column appears only when an administrator sets that limit. Once the laboratory has "
        "set its working week and a turnaround target, it also counts the cases past their due "
        "date and those due today, each opening the case list with that status and due state.",
        setting=_case_delay,
        rows=None,
        values=_by_stage,
        kind=STAGES,
        url="cases:list",
        params=OPEN_CASES,
    ),
    "cases_without_files": Figure(
        key="cases_without_files",
        label="Cases without a requisition file",
        roles=("client_services",),
        section=WORK,
        area="cases",
        icon="file-earmark-arrow-up",
        unit="case",
        definition="Open cases with no requisition file attached that is not withdrawn. The "
        "oldest is by when the case was received.",
        rows=_cases(WITHOUT_FILES),
        url="cases:list",
        params=WITHOUT_FILES,
        oldest=lambda: F("received_at"),
        oldest_word="received",
        ahead="priority",
        demonstration="is_demonstration",
    ),
    "cases_without_clinician": Figure(
        key="cases_without_clinician",
        label="Cases without an ordering clinician",
        roles=("client_services",),
        section=WORK,
        area="cases",
        icon="person-vcard",
        unit="case",
        definition="Open cases with no ordering clinician recorded. The oldest is by when the "
        "case was received.",
        rows=_cases(WITHOUT_CLINICIAN),
        url="cases:list",
        params=WITHOUT_CLINICIAN,
        oldest=lambda: F("received_at"),
        oldest_word="received",
        ahead="priority",
        demonstration="is_demonstration",
    ),
    "cases_without_bill_to": Figure(
        key="cases_without_bill_to",
        label="Cases without a bill-to party",
        roles=("billing",),
        section=WORK,
        area="cases",
        icon="tag",
        unit="case",
        definition="Open cases with no bill-to party recorded under Bill-to and coverage. The "
        "oldest is by when the case was received.",
        rows=_cases(WITHOUT_BILL_TO),
        url="cases:list",
        params=WITHOUT_BILL_TO,
        oldest=lambda: F("received_at"),
        oldest_word="received",
        ahead="priority",
        demonstration="is_demonstration",
    ),
}


def register_figures():
    for figure in FIGURES.values():
        register(figure)
