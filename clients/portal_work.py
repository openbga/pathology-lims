"""The client portal home figures, calculated in the page's authorized snapshot."""

import logging
from dataclasses import replace

from django.db import DatabaseError, transaction
from django.db.models import F

from catalog.selectors import default_priority
from core import dashboards

from .portal_cases import (
    ADDENDUM_OR_AMENDED,
    IN_PROGRESS,
    ON_HOLD,
    UNOPENED,
    additional_reports,
    held_cases,
    in_progress,
    unopened_reports,
)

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
        "Each case counts once, whether ordered or shared as a portal copy. "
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
ADDITIONS = replace(
    REPORTS,
    key="addenda-and-amended-reports",
    label="Addenda and amended reports",
    icon="journal-text",
    definition=(
        "One row per addendum or amended report signed today or in the previous 29 days in the "
        "laboratory's time zone, through the calculation time, including versions you already "
        "opened. The oldest report is measured from signing."
    ),
    rows=lambda reading: additional_reports(reading.reader, reading.now),
    params={"queue": ADDENDUM_OR_AMENDED},
)
HELD = replace(
    CASES,
    key="cases-held",
    label="Cases held for a requisition problem",
    section=dashboards.AT_RISK,
    icon="pause-circle-fill",
    definition=(
        "One row per case with an open requisition hold on the case or any of its parts. "
        "The oldest hold is measured from when the laboratory raised the earliest hold still open."
    ),
    rows=lambda reading: held_cases(reading.reader),
    params={"queue": ON_HOLD},
    oldest=lambda: F("oldest_hold"),
    oldest_word="raised",
    tone="warning",
)
FIGURES = (REPORTS, ADDITIONS, CASES, HELD)


def work_for(user, now):
    """A failure leaves the directory and any successful figure available."""
    reading = dashboards.Reading(reader=user, roles=frozenset(), now=now)
    figures = {key: [] for key, _ in dashboards.SECTIONS}
    failed = set()
    measurable = FIGURES
    try:
        with transaction.atomic():
            priority = default_priority()
    except DatabaseError as error:
        logger.error("portal.work_failed error=%s", type(error).__name__)
        priority = None
        measurable = ()
        failed.update(figure.section for figure in FIGURES)

    for figure in measurable:
        try:
            with transaction.atomic():
                values = dashboards.measure(figure, reading)
        except DatabaseError as error:
            logger.error(
                "portal.figure_failed figure=%s error=%s", figure.key, type(error).__name__
            )
            failed.add(figure.section)
            continue
        figures[figure.section].append(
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
    sections = []
    for key, label in dashboards.SECTIONS:
        rows = figures[key]
        if not rows and key not in failed:
            continue
        waiting = any(row["count"] for row in rows)
        sections.append(
            {
                "key": key,
                "heading_id": f"portal-{key.replace('_', '-')}-heading",
                "label": label,
                "figures": rows,
                "failed": key in failed,
                "clear": not waiting and key not in failed,
                "contact_lab": key == dashboards.AT_RISK and waiting,
            }
        )
    return {
        "sections": sections,
        "definitions": FIGURES,
        "default_priority": priority.name if priority else "",
    }
