"""The Laboratory supervisor's figure of cases waiting to be reported to a registry
(core.dashboards; docs/roadmap.md, Dashboards): the Reportable cases list as it opens."""

from core.dashboards import WORK, Figure, register
from core.lists import filtered_rows


def _waiting(reading):
    from .selectors import queue_of
    from .views import QUEUE_FILTERS

    return filtered_rows(queue_of(reading.reader), {}, **QUEUE_FILTERS)


def _since():
    from django.db.models import F

    return F("waiting_since")


def register_figures():
    register(
        Figure(
            key="reportable_cases_waiting",
            label="Reportable cases to report",
            roles=("supervisor",),
            section=WORK,
            area="cases",
            icon="list-check",
            unit="case",
            definition="Signed cases that match a list of reportable tumors and have no outcome "
            "yet, counted once for each registry. The oldest is the case that has waited longest.",
            rows=_waiting,
            url="reportable:queue",
            oldest=_since,
            oldest_word="signed",
            demonstration="case__is_demonstration",
        )
    )
