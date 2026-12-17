"""Out-of-range values cannot be hidden claims issued by these pages."""

import pytest

from core.models import AuditEvent
from histology.tests import test_staining_concurrency as bench
from histology.tests.test_review_slides_round1 import rendered_inputs
from histology.tests.test_staining_review_round2 import url
from histology.tests.test_staining_review_round3_redraw import main_text, reject

blocks = bench.blocks
slide = bench.slide
ready = bench.ready
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "route,field,bad",
    [
        ("cut", "first", "0"),
        ("prepare", "first", "32768"),
        ("cut-again", "first", "0"),
        ("reject", "expected_revision", "0"),
        # The work claim takes up to 2**63 - 1 (Y2): the first value out of its range.
        ("send-back", "seen_work", str(2**63)),
        ("send-back", "seen_handoffs", str(2**31)),
    ],
)
def test_an_out_of_range_claim_is_not_described_as_a_change_by_a_colleague(
    client,
    supervisor,
    case,
    parts,
    blocks,
    slide,
    ready,
    route,
    field,
    bad,
):
    if route == "cut-again":
        reject(supervisor, case, slide, replace=True)
    targets = {
        "cut": [blocks[0].pk],
        "prepare": [parts[0].pk],
        "cut-again": [slide.pk],
        "reject": [slide.pk],
        "send-back": [],
    }
    client.force_login(supervisor)
    address = url(route, case.pk, *targets[route])
    posted = rendered_inputs(client.get(address).content.decode())
    real = posted[field]
    posted[field] = bad
    if route in {"send-back", "reject"}:
        posted["reason"] = "Synthetic bench review."
        if route == "reject":
            posted["to_cut_again"] = "no"
    before = AuditEvent.objects.count()
    page = client.post(address, posted)
    assert page.status_code == 200 and AuditEvent.objects.count() == before
    assert rendered_inputs(page.content.decode())[field] == real
    message = main_text(page).lower()
    assert "out of date" in message or "incomplete" in message, (
        "An impossible hidden value was attributed to a record change: "
        + str(page.context["form"].non_field_errors())
    )
