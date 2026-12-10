"""Boundary controls for accepted counts and the route to a deferred damaged row."""

import pytest

from core.models import AuditEvent
from histology.models import Slide
from histology.tests import test_staining_review_round7_batch_deferral as previous
from histology.tests.test_staining_review_round8_row_priority import (
    record_from_slides,
    visible_counts,
)

blocks = previous.blocks
legacy = previous.legacy
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("first", "last_entry", "keep_last"),
    [
        ("0.00", "50.0", True),
        ("51", "0.00", False),
        ("2.50", "50.00", True),
        ("50.0", "51.0", False),
    ],
)
def test_actual_row_validation_orders_accepted_cuts_corrections_and_zero(
    client, legacy, first, last_entry, keep_last
):
    address, data, last = legacy
    data.update({"cut-0-count": first, "cut-500-count": last_entry})
    reply = client.post(address, data)
    assert reply.status_code == 200 and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()
    shown = visible_counts(reply)
    assert len(shown) == 500
    first_id, last_id = data["cut-0-block"], str(last.pk)
    assert (last_id in shown, first_id in shown) == (keep_last, not keep_last)
    if keep_last:
        assert shown[last_id] == last_entry
    else:
        assert shown[first_id] == first
    deferred_code, deferred_value = ("A1", first) if keep_last else ("A501", last_entry)
    if deferred_value != "0.00":
        assert f"{deferred_code} ({deferred_value})" in " ".join(
            reply.context["form"].non_field_errors()
        )


def test_a_carried_uncut_block_beyond_the_limit_has_a_working_individual_route(
    client, case, legacy
):
    address, data, last = legacy
    # All 500 ordinary rows already precede this carried row in the old form.
    data["cut-500-count"] = ["2", "4"]
    reply = client.post(address, data)
    assert reply.status_code == 200 and not Slide.objects.exists()
    assert not AuditEvent.objects.filter(action="slide.cut").exists()
    assert str(last.pk) not in visible_counts(reply)
    notices = " ".join(reply.context["form"].non_field_errors())
    assert "A501 (2, 4)" in notices and "Cut slides page" in notices
    record_from_slides(client, case, last, 4)
