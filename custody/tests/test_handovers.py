"""One item's location and its last handler are distinct, attributable facts."""

import pytest
from django.core.exceptions import ValidationError

from core.models import AuditEvent
from custody.events import RECORDED
from custody.models import CustodyEvent
from custody.selectors import case_panel, history
from custody.services import handover
from custody.tests.helpers import edit, location, move, moves, scope

pytestmark = pytest.mark.django_db


def test_place_hand_over_send_and_return(case, material, supervisor, histotechnologist):
    bench = location(supervisor)
    office = location(supervisor, "OFFICE", "office")
    away = location(supervisor, "OUT", "external")
    item = material.slide
    reading = scope(case, item)
    page = history(supervisor, **reading)
    assert page.row.location is None and page.row.handler == ""
    assert page.token and not page.correction_token and not page.events
    placed = move(supervisor, case, item, bench)
    assert placed.action == "placed" and not placed.source_id
    handed = move(supervisor, case, item, bench, histotechnologist)
    assert handed.action == "handed" and handed.previous == placed
    assert handed.relinquished_by == supervisor and handed.received_by == histotechnologist
    assert handed.handler == histotechnologist
    moved = move(histotechnologist, case, item, office)
    assert moved.action == "moved" and moved.previous == handed
    assert not moved.received_by_id and not moved.relinquished_by_id
    sent = move(supervisor, case, item, away)
    assert sent.action == "sent" and sent.relinquished_by == supervisor
    assert not sent.received_by_id and sent.handler == supervisor
    returned = move(histotechnologist, case, item, bench)
    assert returned.action == "returned" and returned.received_by == histotechnologist
    assert not returned.relinquished_by_id and returned.handler == histotechnologist
    page = history(supervisor, **reading)
    assert page.row.location == bench and page.row.handler == histotechnologist.username
    assert page.row.handled_at == returned.occurred_at
    assert [e.pk for e in page.events] == [placed.pk, handed.pk, moved.pk, sent.pk, returned.pk]
    assert page.events[1].relinquished_by == supervisor.username
    assert page.events[1].received_by == histotechnologist.username
    assert AuditEvent.objects.filter(action=RECORDED, after__case=case.pk).count() == 5
    rows = case_panel(supervisor, case)
    assert [r.location for r in rows if r.location] == [bench]


def test_rename_retire_and_correct_preserve_received_history(case, material, supervisor, assistant):
    bench = location(supervisor)
    office = location(supervisor, "OFFICE", "office")
    item = material.part
    placed = move(supervisor, case, item, bench)
    revised = edit(supervisor, bench, name="A different name", is_active=False)
    before = history(assistant, **scope(case, item))
    assert before.row.location.name == revised.name and not before.row.location.is_active
    assert before.events[0].destination.name == bench.name
    assert before.locations == (office,)
    moved = move(assistant, case, item, office)
    assert moved.source.name == revised.name and moved.previous == placed
    request = moves(supervisor, case, item, None, correction=True, reason="Wrong office.")
    corrected = handover(**request)
    assert corrected.action == "corrected" and corrected.handler == assistant
    assert corrected.handled_at == moved.occurred_at
    assert corrected.previous == moved and corrected.actor == supervisor
    assert handover(**request) == corrected
    after = history(supervisor, **scope(case, item))
    assert after.events[-1].corrects_id == moved.pk and after.row.location is None
    assert after.events[-1].reason == "Wrong office."
    assert AuditEvent.objects.get(action=RECORDED, object_id=corrected.pk).reason == "Wrong office."
    for change in [
        dict(reason="Other."),
        dict(destination_id=office.pk),
        dict(receiver_id=assistant.pk),
    ]:
        with pytest.raises(ValidationError):
            handover(**(request | change))
    assert CustodyEvent.objects.count() == 3


def test_location_and_party_validation(case, material, supervisor, assistant, clinic, make_user):
    internal = location(supervisor)
    outside = location(supervisor, "OFFSITE", "external")
    retired = edit(supervisor, location(supervisor, "RETIRED"), is_active=False)
    args = moves(supervisor, case, material.part, internal)
    for destination_id in [True, False, None, "1", -2, 2**63, retired.pk, 2**62]:
        with pytest.raises(ValidationError):
            handover(**(args | {"destination_id": destination_id}))
    for receiver_id in [
        True,
        "1",
        2**63,
        supervisor.pk,
        make_user("external-receiver", client=clinic).pk,
        make_user("inactive-receiver", "billing", is_active=False).pk,
        make_user("owner-receiver", is_superuser=True).pk,
    ]:
        with pytest.raises(ValidationError):
            handover(**(args | {"receiver_id": receiver_id}))
    assert not CustodyEvent.objects.exists()
    move(supervisor, case, material.part, internal)
    for destination, receiver in [(internal, None), (outside, assistant)]:
        with pytest.raises(ValidationError):
            move(supervisor, case, material.part, destination, receiver)
    move(supervisor, case, material.part, outside)
    with pytest.raises(ValidationError):
        move(supervisor, case, material.part, internal, assistant)
    assert CustodyEvent.objects.count() == 2


def test_claim_binds_actor_action_item_and_case(
    case, another_case, material, supervisor, assistant
):
    place = location(supervisor)
    args = moves(supervisor, case, material.slide, place)
    for change in [
        dict(actor=assistant),
        dict(token=None),
        dict(token=args["token"][:-1]),
        dict(token="x" * 513),
        dict(case_id=another_case.pk),
        dict(item_id=material.direct.pk),
        dict(kind="part"),
        dict(correction=True, reason="Test"),
        dict(correction=1),
        dict(reason="Test"),
    ]:
        with pytest.raises(ValidationError):
            handover(**(args | change))
    assert not CustodyEvent.objects.exists()


def test_exact_retry_with_receiver_and_a_correction(case, material, supervisor, assistant):
    place = location(supervisor)
    office = location(supervisor, "DESK", "office")
    args = moves(supervisor, case, material.slide, place, assistant)
    event = handover(**args)
    assert handover(**args) == event
    for change in (dict(receiver_id=None), dict(destination_id=office.pk)):
        with pytest.raises(ValidationError):
            handover(**(args | change))
    correction = moves(
        supervisor, case, material.slide, place, supervisor, correction=True, reason="Misread."
    )
    for change in (
        dict(receiver_id=None),
        dict(reason=""),
        dict(reason="a" * 1001),
        dict(correction=False),
    ):
        with pytest.raises(ValidationError):
            handover(**(correction | change))
    corrected = handover(**correction)
    assert corrected.handler == supervisor and corrected.handled_at == event.handled_at
    assert corrected.previous == event and handover(**correction) == corrected
    assert not corrected.received_by_id and not corrected.relinquished_by_id
    assert CustodyEvent.objects.count() == 2


def test_location_and_material_edits_invalidate_pending_handovers(case, material, supervisor):
    from histology.checking import record_stained

    place = location(supervisor)
    office = location(supervisor, "DESK", "office")
    item = material.slide
    post = moves(supervisor, case, item, place)
    edit(supervisor, place, name="Main desk")
    with pytest.raises(ValidationError, match="changed"):
        handover(**post)
    placed = move(supervisor, case, item, place)
    post = moves(supervisor, case, item, office)
    edit(supervisor, placed.destination.location, is_active=False)
    with pytest.raises(ValidationError, match="changed"):
        handover(**post)
    post = moves(supervisor, case, item, office)
    record_stained(actor=supervisor, case_id=case.pk, slides=[item.pk])
    with pytest.raises(ValidationError, match="changed"):
        handover(**post)
    assert CustodyEvent.objects.count() == 1


def test_correct_only_the_handler_at_the_current_retired_place(
    case, material, supervisor, assistant
):
    shelf = location(supervisor, "SHELF", "storage")
    first = move(supervisor, case, material.block, shelf)
    retired = edit(supervisor, shelf, is_active=False)
    args = moves(
        supervisor,
        case,
        material.block,
        retired,
        assistant,
        correction=True,
        reason="The wrong handler was recorded.",
    )
    corrected = handover(**args)
    assert corrected.previous == first and corrected.handled_at == first.handled_at
    assert corrected.source == corrected.destination == retired.revisions.get(revision=2)
    assert corrected.handler == assistant and corrected.actor == supervisor
    assert not corrected.received_by_id and not corrected.relinquished_by_id
    assert handover(**args) == corrected
    assert history(supervisor, **scope(case, material.block)).row.location == retired


def test_keeping_a_retired_place_requires_an_actual_handler_correction(
    case, material, supervisor, assistant
):
    other = edit(supervisor, location(supervisor, "OTHER"), is_active=False)
    shelf = location(supervisor)
    item = material.part
    move(supervisor, case, item, shelf)
    retired = edit(supervisor, shelf, is_active=False)
    post = moves(supervisor, case, item, retired, assistant, correction=True, reason="Misread.")
    for change in (
        dict(receiver_id=None),
        dict(receiver_id=supervisor.pk),
        dict(reason="  "),
        dict(destination_id=other.pk),
    ):
        with pytest.raises(ValidationError):
            handover(**(post | change))
    with pytest.raises(ValidationError, match="active destination"):
        move(supervisor, case, item, retired, assistant)
    assert CustodyEvent.objects.count() == 1
