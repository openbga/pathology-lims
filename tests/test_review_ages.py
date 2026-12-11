"""Review (rev-dashboards): the age a figure shows on the day the laboratory's clocks go back (a
25-hour calendar day). Synthetic values only."""

from datetime import UTC, datetime

import pytest

from core.dashboards import waited


@pytest.mark.parametrize(
    ("moment", "now"),
    [
        # America/New_York, the test settings' zone: 2026-11-01 has 25 hours (02:00 EDT -> 01:00
        # EST). 00:10 EDT is 04:10 UTC; 24 h 20 min later it is 23:30 EST the same calendar day.
        (datetime(2026, 11, 1, 4, 10, tzinfo=UTC), datetime(2026, 11, 2, 4, 30, tzinfo=UTC)),
        (datetime(2026, 11, 1, 4, 0, tzinfo=UTC), datetime(2026, 11, 2, 4, 59, tzinfo=UTC)),
    ],
)
def test_a_wait_of_more_than_24_hours_never_reads_zero_days(settings, moment, now):
    settings.TIME_ZONE = "America/New_York"
    assert (now - moment).total_seconds() >= 24 * 3600
    assert waited(moment, now) != "0 days"
