"""The Pathologist's dashboard figures (core.dashboards; docs/roadmap.md, "Pathologist's
dashboard"): My cases ready for review and My cases in histology, on the Pathologist's page, and
Unassigned cases ready for review, on the Pathologist's, the Pathologists' assistant's and the
Laboratory supervisor's pages.

"My" means assigned to the signed-in pathologist while they hold the Pathologist role themselves
(signout.selectors.worklist_cases with their own account), exactly as the worklist they open
chooses its owner; a reader who does not (an administrator, a former pathologist) has none.
Each figure counts the rows of the list it opens through that list's own filters
(signout.views.LIST_FILTERS, with the filter form the list uses for the reader), so a figure and
its list count the same cases. Waiting time is from receipt: the product stores no ready time.
Beside each of My cases: how many are overdue and how many are due today (cases.turnaround),
each opening the worklist with that Due filter, once the laboratory has set its working week and a
target. Counts, case numbers and times only: no patient.

Second reviews asked of me and My second reviews to close count the rows of the two panels of the
reader's own worklist through the panels' own querysets (signout.second_review): an open request is
the reviewer's while they can reply, otherwise the case's pathologist's.
"""

from django.db.models import F

from cases.turnaround import figure_due
from core.dashboards import WORK, Figure, register

READY_PARAMS = {"group": "ready"}
HISTOLOGY_PARAMS = {"group": "histology"}
UNASSIGNED_ROLES = ("pathologist", "pathologists_assistant", "supervisor")


def _own_worklist(params):
    def rows(reading):
        from core.lists import filtered_rows

        from .forms import OwnWorklistFilter
        from .permissions import is_pathologist, own_roles
        from .selectors import worklist_cases
        from .views import LIST_FILTERS

        # "My" is the worklist the reader opens without choosing one (signout.views): their own
        # while they hold the Pathologist role themselves, and none otherwise (an administrator,
        # or a former pathologist, whose cases are then on the unassigned list).
        owner = reading.reader.pk if is_pathologist(own_roles(reading.reader)) else 0
        mine = worklist_cases(reading.reader, owner)
        return filtered_rows(mine, params, form_class=OwnWorklistFilter, **LIST_FILTERS)

    return rows


def _unassigned(params):
    def rows(reading):
        from core.lists import filtered_rows

        from .forms import UnassignedFilter
        from .selectors import unassigned_cases
        from .views import LIST_FILTERS

        cases = unassigned_cases(reading.reader)
        return filtered_rows(cases, params, form_class=UnassignedFilter, **LIST_FILTERS)

    return rows


def _asked(reading):
    from .second_review import asked_requests

    return asked_requests(reading.reader)


def _to_close(reading):
    from .second_review import requests_to_close

    return requests_to_close(reading.reader)


def register_figures():
    register(
        Figure(
            key="my_ready_for_review",
            label="My cases ready for review",
            roles=("pathologist",),
            section=WORK,
            area="review",
            icon="journal-text",
            unit="case",
            definition="Cases assigned to you with the status Ready for review. The oldest is by "
            "when the case was received; the product records no time a case became ready.",
            rows=_own_worklist(READY_PARAMS),
            url="signout:worklist",
            params=READY_PARAMS,
            oldest=lambda: F("received_at"),
            oldest_word="received",
            ahead="priority",
            demonstration="is_demonstration",
            due=figure_due,
        )
    )
    register(
        Figure(
            key="my_in_histology",
            label="My cases in histology",
            roles=("pathologist",),
            section=WORK,
            area="review",
            icon="layers",
            unit="case",
            definition="Cases assigned to you that are not ready for review yet (accessioned, at "
            "grossing or in histology). The oldest is by when the case was received.",
            rows=_own_worklist(HISTOLOGY_PARAMS),
            url="signout:worklist",
            params=HISTOLOGY_PARAMS,
            oldest=lambda: F("received_at"),
            oldest_word="received",
            ahead="priority",
            demonstration="is_demonstration",
            due=figure_due,
        )
    )
    register(
        Figure(
            key="second_reviews_asked_of_me",
            label="Second reviews asked of me",
            roles=("pathologist",),
            section=WORK,
            area="review",
            icon="reply",
            unit="second review",
            definition="Second reviews colleagues asked of you that wait for your reply, on cases "
            "still in review. The oldest is by when it was asked.",
            rows=_asked,
            url="signout:worklist",
            panel="second-reviews-asked",
            oldest=lambda: F("requested_at"),
            oldest_word="asked",
            ahead="case__priority",
            demonstration="case__is_demonstration",
        )
    )
    register(
        Figure(
            key="my_second_reviews_to_close",
            label="My second reviews to close",
            roles=("pathologist",),
            section=WORK,
            area="review",
            icon="list-check",
            unit="second review",
            definition="Open second reviews on cases in review assigned to you that have their "
            "reply, or can no longer get one because the reviewer's account is inactive, no longer "
            "holds the Pathologist role or is yours. Each holds the sign-out until you resolve or "
            "withdraw it. The oldest is by the reply, or by the request when no reply can come.",
            rows=_to_close,
            url="signout:worklist",
            panel="second-reviews-to-close",
            oldest=lambda: F("since"),
            oldest_word="began",
            ahead="case__priority",
            demonstration="case__is_demonstration",
        )
    )
    register(
        Figure(
            key="unassigned_ready_for_review",
            label="Unassigned cases ready for review",
            roles=UNASSIGNED_ROLES,
            section=WORK,
            area="review",
            icon="inbox",
            unit="case",
            definition="Cases ready for review that need a pathologist: none is assigned, or the "
            "one assigned can no longer take cases. The oldest is by when the case was received.",
            rows=_unassigned(READY_PARAMS),
            url="signout:unassigned",
            params=READY_PARAMS,
            oldest=lambda: F("received_at"),
            oldest_word="received",
            ahead="priority",
            demonstration="is_demonstration",
            tone="warning",
        )
    )
