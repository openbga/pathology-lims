"""Both date boundaries use the named laboratory zone, including legacy spellings."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.models import AuditEvent
from custody.models import CustodyEvent
from referrals import dispatch
from referrals.models import Dispatch
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, immediate, sending
from .test_dispatch import outside as outside
from .test_dispatch_storage import _entry, _new

pytestmark = pytest.mark.django_db


@pytest.fixture
def received(request, settings):
    zone, instant = getattr(request, "param", ("UTC", "2025-07-01T00:30:00Z"))
    settings.TIME_ZONE = zone
    return datetime.fromisoformat(instant)


@pytest.mark.parametrize(
    "received",
    [("CET", "2025-06-30T22:30:00Z"), ("EET", "2025-06-30T21:30:00Z")],
    indirect=True,
)
def test_summer_receipt_uses_the_next_laboratory_day(
    case, material, supervisor, outside, settings, received
):
    # The same instant at the fixed winter offset would still be June 30.
    fields = sending(supervisor, case, outside, material.block)
    before = received.date()
    assert before == date(2025, 6, 30)
    with pytest.raises(ValidationError, match="case receipt"):
        dispatch.send(**(fields | {"sent_on": before}))
    with pytest.raises(IntegrityError) as rejected, transaction.atomic():
        _entry(_new(case, outside), supervisor, sent_on=before)
    assert rejected.value.__cause__.diag.constraint_name == "referrals_sent_date"

    request = dispatch.send(**(fields | {"sent_on": date(2025, 7, 1)}))
    assert request.revisions.get().time_zone == settings.TIME_ZONE
    with pytest.raises(ValidationError, match="case receipt"):
        dispatch.correct(**correction(supervisor, request, sent_on=before))
    with pytest.raises(IntegrityError) as rejected, transaction.atomic():
        _entry(
            _new(case, outside, sequence=2),
            supervisor,
            sent_on=fields["sent_on"] + timedelta(days=1),
        )
    assert rejected.value.__cause__.diag.constraint_name == "referrals_sent_date"
    assert request.revisions.count() == 1
    immediate()


def test_unknown_zone_fails_closed_without_an_operator_facing_database_error(
    case,
    material,
    supervisor,
    outside,
    monkeypatch,
):
    fields = sending(supervisor, case, outside, material.direct)
    missing = "Missing/Example"
    for zone in (missing, "CETDST", "UTC+00", ""):
        with pytest.raises(IntegrityError) as rejected, transaction.atomic():
            _entry(_new(case, outside), supervisor, time_zone=zone)
        assert rejected.value.__cause__.diag.constraint_name == "referrals_sent_date"

    # Exercise both a zone absent from Python and one Python can name but PostgreSQL cannot.
    for resolve in (lambda: ZoneInfo(missing), lambda: SimpleNamespace(key=missing)):
        monkeypatch.setattr(dispatch, "laboratory_zone", resolve)
        with pytest.raises(ValidationError) as refused:
            dispatch.send(**fields)
        assert refused.value.message_dict == {
            "sent_on": ["Use a date from case receipt through today."]
        }
        assert missing not in str(refused.value)
    assert not Dispatch.objects.exists() and not CustodyEvent.objects.exists()
    assert not AuditEvent.objects.filter(action="referrals.sent").exists()
