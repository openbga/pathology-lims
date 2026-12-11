"""The cases' figures on the dashboards (core.dashboards): the Laboratory supervisor's Work in
progress by stage, and Accessioning and client services' open cases without a requisition file or
without an ordering clinician (docs/roadmap.md, "Laboratory supervisor's dashboard" and
"Accessioning and client services dashboard").

Each counts the case list's records (cases.selectors.readable_cases) through the list's own
filters (cases.views.LIST_FILTERS) with the parameters of the link it opens, so a figure and the
list it opens count the same cases. Counts, case numbers and times only: no patient.
"""

from django.db.models import Count, F, Min, Q

from core.dashboards import STAGES, WORK, Figure, figure_url, register

OPEN_CASES = {"status": "open"}
WITHOUT_FILES = {**OPEN_CASES, "files": "none"}
WITHOUT_CLINICIAN = {**OPEN_CASES, "clinician": "none"}


def _cases(params):
    def rows(reading):
        from core.lists import filtered_rows

        from .models import Case
        from .selectors import readable_cases
        from .views import LIST_FILTERS

        cases = Case.objects.filter(pk__in=readable_cases(reading.reader))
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
    totals = {}
    for index, stage in enumerate(stages):
        at = Q(stage=stage.code)
        totals[f"count_{index}"] = Count("pk", filter=at)
        totals[f"ahead_{index}"] = Count("pk", filter=at & ahead_of_default("priority"))
        totals[f"oldest_{index}"] = Min(F("received_at"), filter=at)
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
        }
        for index, stage in enumerate(stages)
    ]
    return {"count": sum(row["count"] for row in table), "rows": table}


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
        "Each status opens the case list with that status.",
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
