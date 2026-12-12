"""Report work for pathologists and for accessioning and client services."""

from django.db.models import F

from core.dashboards import AT_RISK, WORK, Figure, register
from core.lists import filtered_rows

from .amendment_queues import (
    CLIENT_NOT_TOLD,
    DRAFT_FILTERS,
    DRAFT_PRIORITY,
    ISSUE_FILTERS,
    my_amendments,
)
from .amendments import can_amend
from .contact_selectors import amended_versions
from .delivery_queue import PRIORITY, QUEUE_FILTERS
from .delivery_selectors import pending_versions


def _waiting(reading):
    return filtered_rows(pending_versions(reading.reader), {}, **QUEUE_FILTERS)


UNDELIVERED = Figure(
    key="report_versions_not_delivered",
    label="Report versions not delivered",
    roles=("client_services",),
    section=WORK,
    area="cases",
    icon="envelope",
    unit="version",
    definition="Each signed version with print or fax delivery still to record counts once. "
    "A voided delivery waits again. The oldest is by when the version was signed.",
    rows=_waiting,
    url="reports:undelivered",
    oldest=lambda: F("signed_at"),
    oldest_word="signed",
    ahead=PRIORITY,
    demonstration="report__case__is_demonstration",
)


MY_AMENDMENTS = Figure(
    key="my_amendments_not_signed",
    label="My amendments not signed",
    roles=("pathologist",),
    section=WORK,
    area="review",
    icon="journal-text",
    unit="amendment",
    definition="Your drafts on versions that have not been replaced. Drafts that change "
    "patient identification require Can view patient information. "
    "The oldest is by when you opened the draft.",
    shown=lambda reading: can_amend(reading.reader),
    rows=lambda reading: filtered_rows(my_amendments(reading.reader), {}, **DRAFT_FILTERS),
    url="reports:amendment_worklist",
    oldest=lambda: F("opened_at"),
    oldest_word="opened",
    ahead=DRAFT_PRIORITY,
    demonstration="target__report__case__is_demonstration",
)


CLIENT_NOTICE = Figure(
    key="amended_reports_without_notice",
    label="Amended reports without a client notice",
    roles=("client_services",),
    section=AT_RISK,
    area="cases",
    icon="file-earmark-text",
    unit="version",
    definition="Each amended version with no current record of who at the client was told, "
    "including replaced versions. The oldest is by signing time.",
    rows=lambda reading: filtered_rows(
        amended_versions(reading.reader), CLIENT_NOT_TOLD, **ISSUE_FILTERS
    ),
    url="reports:amended_reports",
    params=CLIENT_NOT_TOLD,
    oldest=lambda: F("signed_at"),
    oldest_word="signed",
    ahead=PRIORITY,
    demonstration="report__case__is_demonstration",
    tone="warning",
)


def register_figures():
    register(UNDELIVERED)
    register(MY_AMENDMENTS)
    register(CLIENT_NOTICE)
