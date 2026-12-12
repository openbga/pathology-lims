"""The client portal home figures, calculated in the page's authorized snapshot."""

import logging
from dataclasses import replace

from django.db import DatabaseError, transaction
from django.db.models import F

from catalog.selectors import default_priority
from core import dashboards

from .portal_cases import IN_PROGRESS, UNOPENED, in_progress, unopened_reports

logger = logging.getLogger(__name__)

CASES = dashboards.Figure(
    key="cases-in-progress",
    label="Cases in progress",
    roles=(),
    section=dashboards.WORK,
    area="cases",
    icon="inbox",
    unit="case",
    definition=(
        "Cases the laboratory has received that are still open, including cases marked Received. "
        "The oldest case is measured from receipt."
    ),
    rows=lambda reading: in_progress(reading.reader),
    url="portal:cases",
    params={"queue": IN_PROGRESS},
    oldest=lambda: F("received_at"),
    oldest_word="received",
    ahead="priority",
    demonstration="is_demonstration",
)
REPORTS = replace(
    CASES,
    key="new-reports",
    label="New reports",
    icon="file-earmark-text",
    unit="report",
    definition=(
        "One row per version signed today or in the previous 29 days in the laboratory's time "
        "zone, through the calculation time, that you have yet to open. Opening a case counts "
        "the versions shown there as opened. "
        "Downloading a PDF opens that version. Browsing the list leaves the count unchanged. "
        "The oldest report is measured from signing."
    ),
    rows=lambda reading: unopened_reports(reading.reader, reading.now),
    params={"queue": UNOPENED},
    oldest=lambda: F("signed_at"),
    oldest_word="signed",
    ahead="report__case__priority",
    demonstration="report__case__is_demonstration",
)
WORK_FIGURES = (REPORTS, CASES)


def work_for(user, now):
    """A failure leaves the directory and any successful figure available."""
    reading = dashboards.Reading(reader=user, roles=frozenset(), now=now)
    figures, failed = [], False
    try:
        with transaction.atomic():
            priority = default_priority()
    except DatabaseError as error:
        logger.error("portal.work_failed error=%s", type(error).__name__)
        return {
            "figures": [],
            "definitions": WORK_FIGURES,
            "failed": True,
            "clear": False,
            "default_priority": "",
        }

    for figure in WORK_FIGURES:
        try:
            with transaction.atomic():
                values = dashboards.measure(figure, reading)
        except DatabaseError as error:
            logger.error(
                "portal.figure_failed figure=%s error=%s", figure.key, type(error).__name__
            )
            failed = True
            continue
        figures.append(
            {
                **values,
                "key": figure.key,
                "label": figure.label,
                "icon": figure.icon,
                "unit": figure.unit,
                "url": dashboards.figure_url(figure),
                "oldest_at": values["oldest"],
                "oldest_word": figure.oldest_word,
                "waited": dashboards.waited(values["oldest"], now),
                "tone": figure.tone,
                "status": dashboards.TONES[figure.tone],
            }
        )
    return {
        "figures": figures,
        "definitions": WORK_FIGURES,
        "failed": failed,
        "clear": not failed and not any(figure["count"] for figure in figures),
        "default_priority": priority.name if priority else "",
    }
