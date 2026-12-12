"""Rejection closes an entire part to handling. A requisition hold leaves it movable."""

from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import AccessRecord, AuditEvent
from custody.events import RECORDED
from custody.evidence import STALE
from custody.models import Action, CustodyEvent
from custody.selectors import case_panel, history
from custody.services import handover
from custody.tests.helpers import location, move, moves, scope
from custody.tests.test_ui import item_url
from histology.services import withdraw_block
from requisitions.services import decide
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, deciding, raised
from requisitions.tests.test_concurrency import in_order
from stations.services import verify
from stations.tests.helpers import scan_args, target

pytestmark = pytest.mark.django_db


def test_rejected_part_keeps_every_item_but_stops_handling_and_corrections(
    client, case, parts, material, supervisor, accessioner, reason, patient
):
    bench = location(supervisor)
    office = location(supervisor, "OFFICE", "office")
    issue = raised(accessioner, case, reason, material.part)
    whole = raised(accessioner, case, reason)
    items = (
        material.part,
        material.block,
        material.uncut,
        material.slide,
        material.aside,
        material.direct,
    )
    pending = []
    for item in items:
        # Both levels of hold are still in effect. Neither prevents a transfer.
        prior = move(supervisor, case, item, bench)
        handling = moves(supervisor, case, item, office)
        correction = moves(supervisor, case, item, None, correction=True, reason="Wrong bench.")
        pending.append((item, prior, handling, correction))
    decided(accessioner, whole)
    decided(accessioner, issue, "reject", reviewed_material=True)

    client.force_login(supervisor)
    panel = case_panel(supervisor, case)
    assert [row.item.identifier for row in panel if row.can_move] == [parts[1].label]
    assert [row.status for row in panel if not row.can_move] == ["Part rejected"] * len(items)
    detail = client.get(reverse("cases:detail", args=[case.pk]))
    for item, prior, handling, correction in pending:
        path = item_url("history", case, item)
        assert path.encode() in detail.content
        page = history(supervisor, **scope(case, item))
        assert not page.closed and not page.row.can_move
        assert not page.token and not page.correction_token and not page.locations
        assert page.row.location == bench and [event.pk for event in page.events] == [prior.pk]
        response = client.get(path)
        assert response.status_code == 200 and b"Part rejected" in response.content
        assert patient.family_name.encode() not in response.content
        for route, request in (("handover", handling), ("correct", correction)):
            assert item_url(route, case, item).encode() not in response.content
            with pytest.raises(ValidationError) as error:
                handover(**request)
            assert error.value.code == "rejected"

    item, _, handling, correction = pending[-1]
    for route, request in (("handover", handling), ("correct", correction)):
        response = client.post(
            item_url(route, case, item),
            {
                "token": request["token"],
                "destination_id": request["destination_id"] or 0,
                "reason": request["reason"],
            },
        )
        assert response.status_code == 200 and response.context["form"] is None
        assert b"Part rejected" in response.content
        assert (
            AccessRecord.objects.get(request_ref=response["X-Request-ID"]).patient_at_read_id
            == patient.pk
        )
    assert (
        CustodyEvent.objects.count()
        == AuditEvent.objects.filter(action=RECORDED).count()
        == len(items)
    )
    assert move(accessioner, case, parts[1], office).destination.location == office


def test_pending_station_location_cannot_move_a_rejected_direct_slide(
    case, material, supervisor, accessioner, reason
):
    bench = location(supervisor)
    office = location(supervisor, "OFFICE", "office")
    prior = move(supervisor, case, material.direct, bench)
    issue = raised(accessioner, case, reason, material.part)
    pending = scan_args(supervisor, target(case, "staining", material.direct), f"{case.number}-A-1")
    decided(accessioner, issue, "reject", reviewed_material=True)
    result = verify(**pending, location_id=office.pk)
    assert result.outcome == "stale" and result.verified_at is None
    event = CustodyEvent.objects.get(scan__isnull=False)
    assert event.action == Action.OBSERVED and event.previous == prior
    assert event.source == event.destination == prior.destination and event.handler_id is None
    page = history(supervisor, **scope(case, material.direct))
    assert not page.row.can_move and page.row.location == bench


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("stop", ["part", "case", "block"])
@pytest.mark.parametrize("stop_first", [True, False])
def test_handover_and_rejection_or_withdrawal_wait_for_each_other(
    case, material, supervisor, accessioner, histotechnologist, reason, stop, stop_first
):
    bench = location(supervisor)
    if stop == "block":
        item = material.uncut
        finish = partial(
            withdraw_block,
            actor=supervisor,
            case_id=case.pk,
            block_id=item.pk,
            expected_revision=item.revision,
            reason="Unused block.",
        )
    else:
        item = material.slide
        issue = raised(accessioner, case, reason, material.part if stop == "part" else None)
        finish = partial(
            decide,
            **deciding(accessioner, issue, "reject", reviewed_material=True, cancel=stop == "case"),
        )
    transfer = partial(handover, **moves(histotechnologist, case, item, bench))
    if stop_first:
        error = in_order(finish, transfer)
        if stop == "block":
            assert error.messages == [STALE]
        else:
            assert error.code == ("closed" if stop == "case" else "rejected")
    else:
        in_order(transfer, finish, refusal=None)
    page = history(histotechnologist, **scope(case, item))
    assert not page.row.can_move and not page.token and not page.correction_token
    assert page.row.location == (None if stop_first else bench)
    assert (
        len(page.events)
        == AuditEvent.objects.filter(action=RECORDED).count()
        == (0 if stop_first else 1)
    )
