"""Review (rev-dashboards, staff dashboards, round 2, N1): a pin worked out when the module was
collected, hours before the test starts, could fall before the receipt time a fixture takes from
the clock. The pins are now worked out as each test starts; this runs the figure with the hour the
reviewer's case used (the hour after a collection three hours earlier). Synthetic data."""

import datetime

import pytest
from django.utils import timezone

from histology.tests.test_rejected_slides import (  # noqa: F401 - fixtures
    blocks,
    figure,
    histo,
    lab,
    laboratory_zone,
    spread,
)

pytestmark = pytest.mark.django_db

_collected = timezone.now() - datetime.timedelta(hours=3)
HOUR = ((_collected + datetime.timedelta(hours=1)).hour + 1) % 24


@pytest.mark.parametrize("spread", [HOUR], indirect=True)
def test_a_pin_from_a_collection_three_hours_earlier(client, supervisor, spread):  # noqa: F811
    shown, _ = figure(client, supervisor)
    assert shown["rate"]["count"] == 3
