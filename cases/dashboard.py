"""The cases' figures on the dashboards (core.dashboards): the Laboratory supervisor's Work in
progress by stage, and Accessioning and client services' open cases without a requisition file or
without an ordering clinician (docs/roadmap.md, "Laboratory supervisor's dashboard" and
"Accessioning and client services dashboard").

Each counts the open cases (cases.selectors.open_cases) through the case list's own filters
(cases.views.LIST_FILTERS) with the parameters of the link it opens, so a figure and the list it
opens count the same cases. Work in progress by stage adds an Overdue / Due today column
(cases.turnaround) once the laboratory has set its working week and a target. Counts, case numbers
and times only: no patient.
"""

from django.db.models import Count, F, Min, Q

from core.dashboards import DUE_STATES, STAGES, WORK, Figure, figure_url, register

from .turnaround import figure_due

OPEN_CASES = {"status": "open"}
WITHOUT_FILES = {**OPEN_CASES, "files": "none"}
WITHOUT_CLINICIAN = {**OPEN_CASES, "clinician": "none"}


def _cases(params):
    def rows(reading):
        from core.lists import filtered_rows

        from .models import Case
        from .selectors import open_cases
        from .views import LIST_FILTERS

        cases = Case.objects.filter(pk__in=open_cases(reading.reader))
        return filtered_rows(cases, params, **LIST_FILTERS)

    return rows


def _by_stage(reading):
    """Open cases by stage, in one aggregate query: for each open stage its cases, how many are
    ahead of the default priority and the oldest by received time; each opens the case list with
    that status (the count the list shows for it)."""
    from catalog.selectors import ahead_of_default

    from .status import open_stages, status_expression

    stages = open_stages()
    rows = _cases(OPEN_CASES)(reading).annotate(stage=status_expression())
    due = {state: figure_due(reading, state) for state, _ in DUE_STATES}
    due = due if all(condition is not None for condition in due.values()) else {}
    totals = {}
    for index, stage in enumerate(stages):
        at = Q(stage=stage.code)
        totals[f"count_{index}"] = Count("pk", filter=at)
        totals[f"ahead_{index}"] = Count("pk", filter=at & ahead_of_default("priority"))
        totals[f"oldest_{index}"] = Min(F("received_at"), filter=at)
        for state, condition in due.items():
            totals[f"{state}_{index}"] = Count("pk", filter=at & condition)
    values = rows.aggregate(**totals)
    figure = FIGURES["work_by_stage"]
    table = [
        {
            "code": stage.code,
            "label": stage.label,
            "count": values[f"count_{index}"],
            "ahead": values[f"ahead_{index}"],
            "oldest": values[f"oldest_{index}"],
            "url": figure_url(figure, {"status": stage.code}),
            "ahead_url": figure_url(figure, {"status": stage.code, "ahead": "yes"}),
            "due": [
                {
                    "state": state,
                    "label": label,
                    "count": values[f"{state}_{index}"],
                    "url": figure_url(figure, {"status": stage.code, "due": state}),
                }
                for state, label in DUE_STATES
                if state in due
            ],
        }
        for index, stage in enumerate(stages)
    ]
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
        "Each status opens the case list with that status. Once the laboratory has set its "
        "working week and a turnaround target, it also counts the cases past their due date and "
        "those due today, each opening the case list with that status and due state.",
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
}


def register_figures():
    for figure in FIGURES.values():
        register(figure)
