"""The send-outs' figure on the Accessioning and client services dashboard (core.dashboards):
those that have waited longer for a report than the laboratory's limit. It counts the rows of the
staff list with the filter it opens (referrals.waiting), so the two cannot disagree."""

from cases.days import DayStart
from core.dashboards import AT_RISK, Figure, register
from core.lab_profile_views import send_out_report_limit_text
from core.lists import filtered_rows

from .waiting import PAST_LIMIT, PRIORITY, send_out_filters, send_outs, sent_cutoff


def _cutoff(reading):
    return sent_cutoff(reading.now, reading.lab)


def _late(reading):
    return filtered_rows(
        send_outs(reading.reader), PAST_LIMIT, **send_out_filters(_cutoff(reading))
    )


def register_figures():
    register(
        Figure(
            key="send_out_reports_past_limit",
            label="Send-out reports past the laboratory's limit",
            roles=("client_services",),
            section=AT_RISK,
            area="cases",
            icon="box-arrow-right",
            unit="send-out",
            definition="Send-outs that wait for the other laboratory's report more than the "
            "laboratory's limit in calendar days after the date sent. The oldest is by the date "
            "sent. One whose latest original was withdrawn waits again from the same date. Ask the "
            "other laboratory, decide whether the client should be told of the delay, then receive "
            "the report or have the request cancelled.",
            rows=_late,
            url="referrals:dispatch-list",
            params=PAST_LIMIT,
            oldest=lambda: DayStart("sent_on"),
            oldest_word="sent",
            oldest_is_day=True,
            ahead=PRIORITY,
            demonstration="dispatch__case__is_demonstration",
            shown=lambda reading: _cutoff(reading) is not None,
            absent="An administrator can set Days before a send-out report counts as late on "
            "Laboratory profile. Open Send-outs with Report set to Waiting for every send-out that "
            "waits.",
            setting=lambda reading: send_out_report_limit_text(reading.lab),
            tone="danger",
        )
    )
