"""The demonstration's export target, once."""

import pytest
from django.core.management import call_command

from outbound.models import ExportTarget, OutboundMessage
from snippets.tests.test_seed import demo_credentials  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_demonstration_has_one_active_target(demo_credentials):  # noqa: F811
    for _ in range(2):
        call_command("seed_demo", verbosity=0)
        assert ExportTarget.objects.get().is_active
    assert not OutboundMessage.objects.exists()
