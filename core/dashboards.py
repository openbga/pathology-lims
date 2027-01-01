"""Dashboards by role: the frame each role's start page is built on (docs/roadmap.md, Dashboards).

A feature app registers its figures here (`register`, from its AppConfig.ready); the dashboard
view (core.views.dashboard) picks the role's page and works out its figures on request.

Who sees which page. Each staff role has a page (ROLES order). A person sees the pages of the
roles they hold (accounts.roles.effective_roles, read in the page's one reading: the admin role
also does the operational roles' work), opens one as "Which page opens" below says, and may
switch between their own pages only. The choice is saved as the `dashboard.role` preference
(core.preferences), presentation only: the role is checked again on every request, and a choice
for a role since taken away falls back to the default page without an error. Holding a page grants
nothing: every figure counts through the same selectors its list uses, which authorize the reader
(cases.selectors.readable_cases), and the list authorizes every request on its own.

What a figure is. A count of the records of one list with one set of that list's filters:
`rows(reading)` gives exactly the queryset the list shows for `params` before sorting and paging
(core.lists.filtered_rows with the list's own filter arguments), so a figure and the list it opens
cannot disagree. Beside the count: how many have a priority ahead of the laboratory's default
(`ahead`, the ORM path to the priority), how long the oldest has waited (`oldest`, the time the
figure's definition names) and how many are demonstration records (`demonstration`, a path to the
mark). All of it is one aggregate query per figure.

Which page opens. The page the person last chose, if they still hold its role; otherwise the
first of their roles (ROLES order) whose page has a figure defined (default_page); otherwise the
first of their roles, which says it counts no work.

What a page shows. Counts, case numbers, identifiers and times only: never a patient's name,
birth date, number or identifier, never narrative, and no breakdown by sex, age or diagnosis.
A figure whose threshold the laboratory has not set (`shown`) is absent, not zero. Sections are
Work, At risk and Performance, in that order; a section without figures for the role is left out.
A section whose query fails shows an error for itself alone and the failure is logged without
record content. Nothing is stored: the page is worked out on each request (answered no-store, as
every signed-in page) and shows when it was worked out.

Times. Ages are in hours under a day and then in calendar days of the laboratory's time zone
(cases.days). Due dates count the laboratory's working days (cases.turnaround): a figure with
`due` shows, beside its count, how many of its rows are overdue and how many are due today, each
opening its list with that Due filter, once the laboratory has set its working week and a target.
"""

import logging
from dataclasses import dataclass, field
from typing import Any

from django.db import DatabaseError, transaction
from django.db.models import Count, Min, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

logger = logging.getLogger(__name__)

WORK, AT_RISK, PERFORMANCE = "work", "at_risk", "performance"
SECTIONS = ((WORK, "Work"), (AT_RISK, "At risk"), (PERFORMANCE, "Performance"))

# Areas group a section's figures as the sidebar groups its items: (key, label, sidebar family).
AREAS = (
    ("clients", "Clients", "clients"),
    ("clinicians", "Clinicians", "clients"),
    ("cases", "Cases", "records"),
    ("review", "Review", "records"),
    ("grossing", "Grossing", "records"),
    ("microtomy", "Microtomy", "records"),
    ("staining", "Staining and checking", "records"),
    ("archive", "Archive", "records"),
    ("charges", "Charge lines", "records"),
    ("screening", "Screening", "records"),
    ("cytology_supervision", "Cytology supervision", "records"),
    ("laboratory", "Laboratory profile", "setup"),
    ("security", "Security settings", "setup"),
    ("emergency", "Emergency access", "setup"),
    ("jobs", "Scheduled jobs", "setup"),
    ("outbound", "Outbound messages", "setup"),
)
# What a figure shows: a count of a list's rows (COUNT); a small table of counts by case stage,
# each opening the list with its stage (STAGES); a count of queue records by group (GROUPED);
# a share of a period with the period before beside it (RATE).
COUNT, STAGES, GROUPED, RATE = "count", "stages", "grouped", "rate"
AREA_ORDER = {key: index for index, (key, _, _) in enumerate(AREAS)}

TONES = {
    "info": "Waiting",
    "warning": "Needs attention",
    "danger": "Overdue",
}


def always(reading):
    return True


@dataclass(frozen=True)
class Figure:
    key: str  # unique, a page's anchor and the test's handle
    label: str
    roles: tuple  # the roles whose page shows it (ROLES names)
    section: str  # WORK, AT_RISK or PERFORMANCE
    area: str  # a key of AREAS
    icon: str  # a Bootstrap Icons name in static/img/icons.svg
    unit: str  # what is counted, singular, for screen readers ("case")
    definition: str  # what it counts, as Queue definitions says it
    rows: Any  # rows(reading) -> the list's queryset for `params`; None with `values`
    url: str  # the list's (or page's) route name
    params: dict = field(default_factory=dict)  # the list's filters this figure opens
    fragment: str = ""  # a section of the page it opens ("notices"), without "#"
    # The id of a panel that is on the page only while it has rows: the figure opens it, or the
    # page itself at 0. A panel has no filters, so the count ahead of the default has no link.
    panel: str = ""
    kind: str = COUNT  # COUNT, STAGES, GROUPED or RATE
    # values(reading) -> the figure's numbers, for a figure that is not one aggregate of `rows`
    # (a stage table, a rate, or a count a page other than a list shows): a dict with "count"
    # and, by kind, "rows" (STAGES or GROUPED: label, count, ahead, oldest, url; STAGES also due)
    # and "due_columns", or "denominator",
    # "previous", "previous_denominator", "period" and "previous_period" (RATE). One query.
    values: Any = None
    oldest: Any = None  # oldest() -> an expression on rows: the time the oldest has waited from
    oldest_word: str = ""  # what that time is, after "Oldest": "received", "cut"
    # The oldest is a date (cases.days.DayStart), so Queue definitions gives no time of day.
    oldest_is_day: bool = False
    ahead: str = ""  # ORM path from rows to the priority, for the count ahead of the default
    demonstration: str = ""  # ORM path from rows to a demonstration mark
    shown: Any = always  # shown(reading) -> whether the reader and laboratory qualify
    absent: str = ""  # explain missing settings only. Hide unauthorized figures entirely.
    # setting(reading) -> the laboratory's threshold the figure uses, as shown on the page that
    # sets it ("24 hours", marked as a demonstration value in the demonstration), or None
    setting: Any = None
    tone: str = "info"
    # due(reading, state) -> a Q on rows: those that are `state` (one of DUE_STATES) on the
    # reading's day, the condition the list's Due filter applies; None while no due date can be
    # worked out (cases.turnaround.figure_due). Counted in the figure's one aggregate query.
    due: Any = None


# The due states a figure with `due` counts, as the lists' Due filter names them.
DUE_STATES = (("overdue", "overdue"), ("today", "due today"))


@dataclass
class Reading:
    """What every figure of one page is worked out from, read once in the page's reading."""

    reader: Any  # the account as read in the page's reading (core.concurrency.reading_account)
    roles: frozenset  # its effective roles in the same reading
    now: Any  # the moment the page is worked out
    lab: Any = None  # the laboratory row (core.models.Lab), None before setup
    default_priority: str = ""  # the default priority's name, "" when none is marked
    memo: dict = field(default_factory=dict)  # what figures read once per page (the calendar)


_FIGURES = {}


def register(figure):
    """Add a figure to the pages of its roles. Called from an AppConfig.ready."""
    if figure.key in _FIGURES and _FIGURES[figure.key] != figure:
        raise ValueError(f"Dashboard figure {figure.key!r} is registered twice.")
    if figure.section not in dict(SECTIONS) or figure.area not in AREA_ORDER:
        raise ValueError(f"Dashboard figure {figure.key!r} names an unknown section or area.")
    _FIGURES[figure.key] = figure


def figures():
    return list(_FIGURES.values())


def figures_for(role):
    return [figure for figure in _FIGURES.values() if role in figure.roles]


def pages_for(roles):
    """The dashboard pages a person with these effective roles may open, in ROLES order: one per
    staff role they hold."""
    from accounts.roles import ROLES

    return [role for role in ROLES if role in roles]


def default_page(pages):
    """The page that opens unless the person chose another: the first of their pages (ROLES
    order) that has a figure defined for it, shown or not (a figure absent while its threshold is
    unset still counts), so a role without a dashboard figure does not open ahead of one that
    counts work. The first page when none has a figure."""
    for role in pages:
        if figures_for(role):
            return role
    return pages[0] if pages else None


def chosen_page(pages, asked, saved):
    """The page to show: the one asked for if the person holds it, else the saved choice if they
    still hold it, else default_page. None when they hold no staff role."""
    # Keep the registered role for the page and its diagnostics.
    for candidate in (asked, saved):
        for role in pages:
            if role == candidate:
                return role
    return default_page(pages)


def figure_url(figure, params=None):
    url = reverse(figure.url)
    params = figure.params if params is None else params
    url = f"{url}?{urlencode(params)}" if params else url
    return f"{url}#{figure.fragment}" if figure.fragment else url


def _opens(figure, count):
    """What the figure opens: its list, or its panel while that panel has a row."""
    url = figure_url(figure)
    return f"{url}#{figure.panel}" if figure.panel and count else url


def measure(figure, reading):
    """The figure's count, the count ahead of the default priority, the oldest time and the
    count of demonstration records, in one aggregate query over the list's own rows; or what
    the figure's own `values` gives."""
    if figure.values is not None:
        return figure.values(reading)
    totals = {"count": Count("pk")}
    if figure.ahead:
        from catalog.selectors import ahead_of_default

        totals["ahead"] = Count("pk", filter=ahead_of_default(figure.ahead))
    if figure.oldest is not None:
        totals["oldest"] = Min(figure.oldest())
    if figure.demonstration:
        totals["demonstration"] = Count("pk", filter=Q(**{figure.demonstration: True}))
    if figure.due is not None:
        for state, _ in DUE_STATES:
            condition = figure.due(reading, state)
            if condition is not None:
                totals[f"due_{state}"] = Count("pk", filter=condition)
    return figure.rows(reading).aggregate(**totals)


def _due(figure, values):
    """A figure's due counts as the page shows them, or None when it counts none."""
    if figure.due is None or "due_overdue" not in values:
        return None
    return [
        {
            "state": state,
            "label": label,
            "count": values[f"due_{state}"],
            "url": figure_url(figure, {**figure.params, "due": state}),
        }
        for state, label in DUE_STATES
    ]


def waited(moment, now):
    """How long ago `moment` was, in words: hours under a day, then calendar days of the
    laboratory's time zone. Hours also while both fall on the same laboratory date, which a
    25-hour day (the clocks going back) allows past 24 hours: never "0 days". None for no
    moment."""
    from cases.days import laboratory_date

    if moment is None:
        return None
    seconds = (now - moment).total_seconds()
    if seconds < 3600:
        return "under 1 hour"
    days = (laboratory_date(now) - laboratory_date(moment)).days
    if seconds < 24 * 3600 or days < 1:
        hours = int(seconds // 3600)
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{days} day{'s' if days != 1 else ''}"


def laboratory_time(moment):
    """An instant as the laboratory reads it, in its own zone (cases.days), whatever zone is
    active: "2026-12-10 14:05 EST"."""
    from cases.days import laboratory_zone

    if moment is None:
        return ""
    return timezone.localtime(moment, laboratory_zone()).strftime("%Y-%m-%d %H:%M %Z")


def share(count, denominator):
    """`count` of `denominator` as a percentage with one decimal, or None when there is none.
    Rounded as Quality indicators rounds it, so the two show one share for the same counts."""
    from .quality import per_hundred

    rate = per_hundred(count, denominator)
    return None if rate is None else f"{rate}%"


def _table_rows(rows, reading):
    return [
        {
            **row,
            "oldest_text": laboratory_time(row.get("oldest") if row["count"] else None),
            "waited": waited(row.get("oldest") if row["count"] else None, reading.now),
            "delayed_waited": waited(row.get("delayed_oldest"), reading.now),
        }
        for row in rows
    ]


def _shown_figure(figure, reading):
    values = measure(figure, reading)
    count = values["count"]
    oldest = values.get("oldest") if count else None
    extra = {}
    if figure.kind in (STAGES, GROUPED):
        extra["rows"] = _table_rows(values["rows"], reading)
        # The Overdue / Due today column, each row's "due" (state, label, count, url).
        extra["due_columns"] = bool(values.get("due_columns"))
    elif figure.kind == RATE:
        extra["rate"] = {
            "count": count,
            "denominator": values["denominator"],
            "share": share(count, values["denominator"]),
            "period": values["period"],
            "previous": values["previous"],
            "previous_denominator": values["previous_denominator"],
            "previous_share": share(values["previous"], values["previous_denominator"]),
            "previous_period": values["previous_period"],
            "previous_url": values.get("previous_url", ""),
            "numerator_label": values["numerator_label"],
            "denominator_label": values["denominator_label"],
        }
    return {
        **extra,
        "kind": figure.kind,
        "key": figure.key,
        "label": figure.label,
        "area": figure.area,
        "icon": figure.icon,
        "unit": figure.unit,
        "definition": figure.definition,
        "url": values.get("url") or _opens(figure, count),
        "count": count,
        "holding": values.get("holding"),
        "holding_url": figure_url(figure, {**figure.params, "holding": "yes"})
        if "holding" in values
        else "",
        "ahead": values.get("ahead") if figure.ahead else None,
        # The list of those ahead of the default priority: the same list with Priority order.
        "ahead_url": figure_url(figure, {**figure.params, "ahead": "yes"})
        if figure.ahead and not figure.panel
        else "",
        # A panel has no such filter: Queue definitions gives its count without a link. Kept apart
        # from `ahead`, because the portal's definitions are Figures, not these values.
        "ahead_in_panel": values.get("ahead") if figure.ahead and figure.panel else None,
        "oldest_at": oldest,
        "oldest_text": laboratory_time(oldest)[:10]
        if figure.oldest_is_day
        else laboratory_time(oldest),
        "oldest_word": figure.oldest_word,
        "waited": waited(oldest, reading.now),
        "demonstration": values.get("demonstration") or 0,
        "setting": figure.setting(reading) if figure.setting else "",
        "tone": figure.tone,
        "status": TONES[figure.tone],
        "due": _due(figure, values),
    }


def _areas(rows):
    groups = []
    for key, name, family in AREAS:
        items = [row for row in rows if row["area"] == key]
        if items:
            groups.append(
                {
                    "key": key,
                    "name": name,
                    "family": family,
                    "figures": [row for row in items if row["kind"] == COUNT],
                    "tables": [row for row in items if row["kind"] != COUNT],
                }
            )
    return groups


def page(role, reading):
    """The sections of `role`'s page for this reading, in order: each a dict with its key,
    label, its figures grouped by area, whether it failed and whether all its counts are zero.
    Absent figures (threshold not set) are listed apart, for Queue definitions."""
    sections = []
    absent = []
    for key, label in SECTIONS:
        chosen = [figure for figure in figures_for(role) if figure.section == key]
        if not chosen:
            continue
        rows, failed = [], False
        for figure in sorted(chosen, key=lambda f: AREA_ORDER[f.area]):
            try:
                # A savepoint each: a failed query leaves the page's reading usable for the rest.
                with transaction.atomic():
                    if figure.shown(reading):
                        rows.append(_shown_figure(figure, reading))
                    elif figure.absent:
                        absent.append(
                            {"key": figure.key, "label": figure.label, "absent": figure.absent}
                        )
            except DatabaseError as error:
                # The figure and the kind of failure, never the query, its values or a record.
                logger.error(
                    "dashboard.figure_failed role=%s section=%s figure=%s error=%s",
                    role,
                    key,
                    figure.key,
                    type(error).__name__,
                )
                failed = True
        if not rows and not failed:
            continue  # every figure of the section is absent: the section is left out too
        sections.append(
            {
                "key": key,
                "label": label,
                "failed": failed,
                "areas": [] if failed else _areas(rows),
                "figures": [] if failed else rows,
                "clear": not failed and not any(row["count"] for row in rows),
            }
        )
    return sections, absent
