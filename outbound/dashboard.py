"""The Administrator's figure of failed outbound messages (core.dashboards; docs/roadmap.md,
Dashboards): the Outbound messages list with Status Failed, so a figure and its list agree."""

from core.dashboards import AT_RISK, Figure, register
from core.lists import filtered_rows

PARAMS = {"status": "failed"}


def _failed(reading):
    from .selectors import messages_of
    from .views import MESSAGE_FILTERS

    return filtered_rows(messages_of(reading.reader), PARAMS, **MESSAGE_FILTERS)


def _first_attempt():
    from django.db.models import F

    return F("first_attempt_at")


def register_figures():
    register(
        Figure(
            key="outbound_messages_failed",
            label="Outbound messages that failed",
            roles=("admin",),
            section=AT_RISK,
            area="outbound",
            icon="file-earmark-arrow-up",
            unit="message",
            definition="Outbound messages that failed for good and were not resent. The oldest is "
            "by its first attempt.",
            rows=_failed,
            url="outbound:messages",
            params=PARAMS,
            oldest=_first_attempt,
            oldest_word="first tried",
            demonstration="version__report__case__is_demonstration",
            tone="warning",
        )
    )
