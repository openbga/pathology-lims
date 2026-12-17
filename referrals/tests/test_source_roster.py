"""A received original fixes the send-out roster even before the first deferred check."""

import pytest
from django.db import IntegrityError, connection, transaction

from attachments.models import Attachment
from custody.models import CustodyEvent
from referrals import sources
from referrals.models import Dispatch, Source
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import outside as outside
from .test_dispatch_roster import _line, _start
from .test_sources import action, intake


@pytest.mark.django_db
@pytest.mark.parametrize("withdraw", [False, True])
def test_receipt_prevents_a_late_line_within_the_declared_count(
    case, material, supervisor, outside, withdraw
):
    with pytest.raises(IntegrityError, match="original roster"), transaction.atomic():
        request = _start(case, outside, supervisor, 2)
        _line(request, supervisor, material.block)
        source = sources.upload(**intake(supervisor, request))
        if withdraw:
            sources.withdraw(**action(supervisor, request))
        with connection.cursor() as cursor:
            cursor.execute("SELECT referrals_has_source(%s)", [request.pk])
            assert cursor.fetchone()[0]
        assert request.lines.count() == 1 and request.item_count == 2
        _line(request, supervisor, material.direct)
    assert not Dispatch.objects.exists() and not CustodyEvent.objects.exists()
    assert not Source.objects.filter(pk=source.pk).exists() and not Attachment.objects.exists()
