"""The demonstration's archive boxes, and a second run that adds nothing."""

import pytest
from django.core.management import call_command

from archive.models import Box, Filing
from archive.seed import DEMO_BOXES
from snippets.tests.test_seed import demo_credentials  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_demonstration_adds_its_empty_boxes_once(demo_credentials):  # noqa: F811
    call_command("seed_demo", verbosity=0)
    assert list(Box.objects.order_by("code").values_list("code", "room", "cabinet", "drawer")) == (
        sorted(DEMO_BOXES)
    )
    assert not Filing.objects.exists()
    call_command("seed_demo", verbosity=0)
    assert Box.objects.count() == len(DEMO_BOXES)
