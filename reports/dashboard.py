"""Report work for pathologists and for accessioning and client services."""

from django.db.models import F

from core.dashboards import AT_RISK, WORK, Figure, register
from core.lab_profile_views import unopened_report_limit_text
from core.lists import filtered_rows
from signout.permissions import can_take

from .amendment_queues import (
    CLIENT_NOT_TOLD,
    DRAFT_FILTERS,
    DRAFT_PRIORITY,
    ISSUE_FILTERS,
    corrected_results,
    my_amendments,
)
from .amendments import can_amend
from .call_queue import PRIORITY as FINDINGS_PRIORITY
from .call_queue import QUEUE_FILTERS as FINDINGS_FILTERS
from .call_queue import ROUTE as FINDINGS_ROUTE
from .call_queue import Scope, outstanding_cases
from .clinical_queue import CASE_FILTERS, ready_to_sign
from .contact_selectors import amended_versions
from .delivery_queue import PRIORITY, QUEUE_FILTERS
from .delivery_selectors import pending_versions
from .opening import waiting_cutoff
from .services import can_add_addendum
from .unopened_queue import PAST_LIMIT, unopened_filters, unopened_versions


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


def _unopened_cutoff(reading):
    return waiting_cutoff(reading.now, reading.lab)


NOT_OPENED = Figure(
    key="reports_not_opened_past_limit",
    label="Reports not opened past the laboratory's limit",
    roles=("client_services",),
    section=AT_RISK,
    area="cases",
    icon="eye-slash",
    unit="version",
    definition="Signed versions that no portal account of the ordering organization has opened "
    "more than the laboratory's limit in calendar days after signing. An amendment of a version "
    "nobody opened waits from the same time as that version. The oldest is by that time. A "
    "version leaves when it is opened, replaced, or delivered to the practice by print or fax. "
    "Call the practice and record the call in the case's Call log.",
    rows=lambda reading: filtered_rows(
        unopened_versions(reading.reader), PAST_LIMIT, **unopened_filters(_unopened_cutoff(reading))
    ),
    url="reports:unopened",
    params=PAST_LIMIT,
    oldest=lambda: F("follow_up__waits_from"),
    oldest_word="waiting",
    ahead=PRIORITY,
    demonstration="report__case__is_demonstration",
    shown=lambda reading: _unopened_cutoff(reading) is not None,
    absent="An administrator can set Days before an unopened report counts as late on Laboratory "
    "profile. Open Reports not opened for every version that waits.",
    setting=lambda reading: unopened_report_limit_text(reading.lab),
    tone="danger",
)


MY_AMENDMENTS = Figure(
    key="my_amendments_not_signed",
    label="My amendments not signed",
    roles=("pathologist",),
    section=WORK,
    area="review",
    icon="journal-text",
    unit="amendment",
    definition="Your drafts on versions that have not been replaced. Can view patient "
    "information is required if your draft changes patient identification, selects an original "
    "for a send-out correction, or the version needs send-out review. "
    "If your latest saved draft corrects a gynecologic finding, it counts only while you hold "
    "Can supervise cytology. When that capability returns, the draft counts again if you can "
    "still resume it on an unreplaced version. The oldest is by when you opened the draft.",
    shown=lambda reading: can_amend(reading.reader),
    rows=lambda reading: filtered_rows(my_amendments(reading.reader), {}, **DRAFT_FILTERS),
    url="reports:amendment_worklist",
    oldest=lambda: F("opened_at"),
    oldest_word="opened",
    ahead=DRAFT_PRIORITY,
    demonstration="target__report__case__is_demonstration",
)


CLINICAL_TO_SIGN = Figure(
    key="clinical_cases_ready_to_sign",
    label="Clinical cases ready to sign",
    roles=("pathologist",),
    section=WORK,
    area="review",
    icon="file-earmark-text",
    unit="case",
    definition="Clinical cases with the status Ready for review. Nobody is assigned to them, so "
    "every pathologist with Can sign out cases sees the same count. A case on requisition hold "
    "counts too. The oldest is by when the case was received.",
    shown=lambda reading: can_add_addendum(reading.reader),
    rows=lambda reading: filtered_rows(ready_to_sign(reading.reader), {}, **CASE_FILTERS),
    url="reports:clinical_to_sign",
    oldest=lambda: F("received_at"),
    oldest_word="received",
    ahead="priority",
    demonstration="is_demonstration",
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


CORRECTED_RESULTS = Figure(
    key="corrected_results_without_amendment",
    label="Corrected results waiting for an amendment",
    roles=("pathologist",),
    section=AT_RISK,
    area="review",
    icon="pencil-square",
    unit="case",
    definition="Each signed clinical case counts once while its latest original or amended report "
    "gives a result that has since been corrected and reviewed. The case stops counting "
    "when no such result is left, for example once each is in a signed amendment. A correction "
    "still waiting for its review does not count. The oldest is by the earliest of those reviews.",
    shown=lambda reading: can_amend(reading.reader),
    rows=lambda reading: filtered_rows(corrected_results(reading.reader), {}, **QUEUE_FILTERS),
    url="reports:corrected_results",
    oldest=lambda: F("since"),
    oldest_word="reviewed",
    ahead=PRIORITY,
    demonstration="report__case__is_demonstration",
    tone="warning",
)


def _findings(reading, scope):
    return filtered_rows(outstanding_cases(reading.reader, scope), {}, **FINDINGS_FILTERS)


_FINDINGS_DEFINITION = (
    "Each case with at least one significant finding awaiting a recorded communication counts "
    "once. The oldest is by the earliest flag still awaiting a communication."
)

MY_OUTSTANDING_FINDINGS = Figure(
    key="my_significant_findings_without_call",
    label="My significant findings without a call",
    roles=("pathologist",),
    section=AT_RISK,
    area="review",
    icon="telephone",
    unit="case",
    definition="Cases currently assigned to you, including signed-out cases. "
    + _FINDINGS_DEFINITION,
    shown=lambda reading: can_take(reading.reader),
    rows=lambda reading: _findings(reading, Scope.MINE),
    url=FINDINGS_ROUTE,
    params={"scope": Scope.MINE},
    oldest=lambda: F("oldest_flagged_at"),
    oldest_word="flagged",
    ahead=FINDINGS_PRIORITY,
    demonstration="is_demonstration",
    tone="warning",
)

CLINICAL_OUTSTANDING_FINDINGS = Figure(
    key="clinical_findings_without_call",
    label="Clinical findings without a call",
    roles=("pathologist",),
    section=AT_RISK,
    area="review",
    icon="telephone",
    unit="case",
    definition="Clinical cases, before or after sign-out. Nobody is assigned to them, so every "
    "pathologist with Can sign out cases sees the same count. " + _FINDINGS_DEFINITION,
    shown=lambda reading: can_add_addendum(reading.reader),
    rows=lambda reading: _findings(reading, Scope.CLINICAL),
    url=FINDINGS_ROUTE,
    params={"scope": Scope.CLINICAL},
    oldest=lambda: F("oldest_flagged_at"),
    oldest_word="flagged",
    ahead=FINDINGS_PRIORITY,
    demonstration="is_demonstration",
    tone="warning",
)

ALL_OUTSTANDING_FINDINGS = Figure(
    key="significant_findings_without_call",
    label="Significant findings without a call",
    roles=("supervisor",),
    section=AT_RISK,
    area="cases",
    icon="telephone",
    unit="case",
    definition="Includes signed-out cases and cases without an active assignee. "
    + _FINDINGS_DEFINITION,
    rows=lambda reading: _findings(reading, Scope.ALL),
    url=FINDINGS_ROUTE,
    params={"scope": Scope.ALL},
    oldest=lambda: F("oldest_flagged_at"),
    oldest_word="flagged",
    ahead=FINDINGS_PRIORITY,
    demonstration="is_demonstration",
    tone="warning",
)


def register_figures():
    register(UNDELIVERED)
    register(CLINICAL_TO_SIGN)
    register(MY_AMENDMENTS)
    register(CLIENT_NOTICE)
    register(NOT_OPENED)
    register(CORRECTED_RESULTS)
    register(MY_OUTSTANDING_FINDINGS)
    register(CLINICAL_OUTSTANDING_FINDINGS)
    register(ALL_OUTSTANDING_FINDINGS)
