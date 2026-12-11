"""Sign-offs (core.signoffs): the moment of signing, as the application's clock gives it or as a
caller that prints it read the clock. Synthetic data only."""

from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from core import signoffs

pytestmark = pytest.mark.django_db


@pytest.fixture
def signer():
    return get_user_model().objects.create_user("signoff-signer", "s@example.invalid", "x")


def sign(signer, **kwargs):
    with transaction.atomic():
        return signoffs.sign(
            signer=signer,
            meaning="approved",
            record_type="example.record",
            record_id=1,
            facts={"reference": "EX-1"},
            **kwargs,
        )


def test_a_sign_off_is_timed_now_by_default(signer):
    before = timezone.now()
    made = sign(signer)
    assert before <= made.signed_at <= timezone.now()
    assert signoffs.intact(made)


def test_a_moment_read_by_the_caller_is_kept_exactly(signer):
    moment = timezone.now() - timedelta(seconds=2)
    made = sign(signer, signed_at=moment)
    assert made.signed_at == moment and signoffs.intact(made)
    assert signoffs.signed(made)["signed_at"] == moment.astimezone(UTC).isoformat(
        timespec="microseconds"
    )


@pytest.mark.parametrize(
    "moment",
    [datetime(2026, 1, 1, 12, 0), "2026-01-01T12:00:00+00:00", timezone.now() + timedelta(hours=1)],
    ids=["naive", "text", "future"],
)
def test_a_moment_that_is_not_an_aware_past_instant_is_refused(signer, moment):
    with pytest.raises(ValueError):
        sign(signer, signed_at=moment)
