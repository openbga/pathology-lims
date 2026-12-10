"""Run the actual grossing queue regression with the clock pinned before its fixtures run."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from cases.days import laboratory_date
from cases.models import Case
from histology.tests import test_review_facts as queue_review

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fixed_clock(request, monkeypatch, settings):
    lab_zone, utc_instant = request.param
    instant = datetime.fromisoformat(utc_instant)
    settings.TIME_ZONE = lab_zone
    # The shared accession_args fixture itself obtains a default receipt one hour ago.
    # Set the clock before it and the queue test obtain their respective instants.
    monkeypatch.setattr(timezone, "now", lambda: instant)
    with timezone.override(None):
        assert timezone.get_current_timezone() == ZoneInfo(lab_zone)
        yield instant


@pytest.mark.parametrize(
    "fixed_clock",
    [
        pytest.param(("UTC", "2025-01-04T00:59:59+00:00"), id="one-second-before-window"),
        pytest.param(("UTC", "2025-01-04T01:00:00+00:00"), id="window-start"),
        pytest.param(("UTC", "2025-01-04T02:59:59+00:00"), id="last-second-of-window"),
        pytest.param(("UTC", "2025-01-04T03:00:00+00:00"), id="window-end"),
        pytest.param(("UTC", "2025-01-04T12:00:00+00:00"), id="midday"),
        pytest.param(("America/New_York", "2025-01-01T07:00:00+00:00"), id="new-york-new-year"),
        pytest.param(("America/New_York", "2025-03-09T07:15:00+00:00"), id="spring-clock-jump"),
        pytest.param(("America/New_York", "2025-11-02T06:30:00+00:00"), id="autumn-repeated-hour"),
        pytest.param(("Asia/Kathmandu", "2025-04-30T20:15:00+00:00"), id="fractional-offset"),
        pytest.param(("Pacific/Kiritimati", "2025-01-01T12:00:00+00:00"), id="date-line"),
        pytest.param(("UTC", "2024-03-01T02:00:00+00:00"), id="leap-day-boundary"),
    ],
    indirect=True,
)
def test_grossing_queue_remains_ordered_at_laboratory_date_boundaries(
    fixed_clock,
    client,
    assistant,
    supervisor,
    accessioner,
    accession_args,
    routine,
    stat,
    punch,
    formalin,
):
    # Exercise accession validation, both requests to the real queue, and all original
    # queue order, part count and stage assertions. No queue or domain behavior is mocked.
    queue_review.test_queue_order_and_stages_with_a_retired_priority_and_parts_grossed_out_of_order(
        client, assistant, supervisor, accessioner, accession_args, routine, stat, punch, formalin
    )
    rows = list(Case.objects.order_by("received_at").values_list("received_at", "collected_on"))
    receipts = [fixed_clock - timedelta(hours=hours) for hours in (3, 2, 1)]
    assert [received for received, _ in rows] == receipts
    assert all(collected <= laboratory_date(received) for received, collected in rows)
