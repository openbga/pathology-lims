"""Adding and moving archive boxes, filing signed-out blocks and slides and removing them."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from archive import services
from archive.models import Box, Filing
from core.models import AuditEvent
from histology.checking import reject_slide
from histology.microtomy import Cut, cut_slides
from histology.models import slide_label

pytestmark = pytest.mark.django_db


def events(action):
    return list(AuditEvent.objects.filter(action=action).order_by("occurred_at", "id"))


def file(actor, box, identifier):
    return services.file_item(actor=actor, box_id=box.pk, identifier=identifier)


def test_a_filer_adds_a_box_with_its_position_and_an_audit_event(box, histotechnologist):
    assert (box.code, box.position, box.revision) == (
        "BOX-001",
        "Archive room A · Block cabinet 1 · Drawer 2",
        1,
    )
    [created] = events(services.BOX_CREATED)
    assert created.actor == histotechnologist and created.after["code"] == "BOX-001"
    with pytest.raises(ValidationError) as error:
        services.create_box(actor=histotechnologist, code="BOX-001", room="R", cabinet="C")
    assert "code" in error.value.message_dict


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"code": "box 1"}, "code"),
        ({"room": "  "}, "room"),
        ({"cabinet": ""}, "cabinet"),
        ({"drawer": "x" * 81}, "drawer"),
        ({"room": "A\x00B"}, "room"),
    ],
)
def test_an_invalid_box_is_refused_with_the_field_named(supervisor, changes, field):
    values = {"code": "BOX-9", "room": "Room", "cabinet": "Cabinet", "drawer": "", **changes}
    with pytest.raises(ValidationError) as error:
        services.create_box(actor=supervisor, **values)
    assert field in error.value.message_dict
    assert not Box.objects.exists()


def test_other_roles_and_portal_accounts_change_nothing(signed, box, pathologist, portal_user):
    for user in (pathologist, portal_user):
        with pytest.raises(PermissionDenied):
            services.create_box(actor=user, code="BOX-X", room="R", cabinet="C")
        with pytest.raises(PermissionDenied):
            file(user, box, signed.block_id)
        with pytest.raises(PermissionDenied):
            services.move_box(
                actor=user,
                box_id=box.pk,
                expected_revision=1,
                room="R",
                cabinet="C",
                drawer="",
                reason="Moved",
            )
    assert not Filing.objects.exists()


def test_signed_out_blocks_and_slides_are_filed_once(signed, box, histotechnologist):
    filed = file(histotechnologist, box, signed.block_id)
    assert not filed.already and not filed.moved_from
    assert filed.filing.block_id == signed.block.pk and filed.filing.box_id == box.pk
    file(histotechnologist, box, signed.slide_id)
    again = file(histotechnologist, box, signed.block_id)
    assert again.already and again.filing.pk == filed.filing.pk
    assert Filing.objects.filter(box=box, ended_at__isnull=True).count() == 2
    filed_events = events(services.ITEM_FILED)
    assert len(filed_events) == 2
    assert filed_events[0].after == {
        "box": box.pk,
        "block": signed.block.pk,
        "slide": None,
        "case": signed.case.pk,
        "previous": None,
    }


def test_filing_in_another_box_moves_the_item_and_keeps_the_earlier_filing(
    signed, box, other_box, supervisor
):
    first = file(supervisor, box, signed.slide_id).filing
    moved = file(supervisor, other_box, signed.slide_id)
    assert moved.moved_from == "BOX-001" and moved.filing.previous_id == first.pk
    first.refresh_from_db()
    assert first.ended_at == moved.filing.filed_at and first.ended_by == supervisor
    assert first.removal_reason == ""
    [_, event] = events(services.ITEM_FILED)
    assert event.before["box"] == box.pk and event.after["box"] == other_box.pk


@pytest.mark.parametrize(
    ("identifier", "message"),
    [
        ("S26-999999-A1", services.UNKNOWN),
        ("not a label", services.UNKNOWN),
    ],
)
def test_an_unknown_identifier_is_refused(signed, box, histotechnologist, identifier, message):
    with pytest.raises(ValidationError) as error:
        file(histotechnologist, box, identifier)
    assert error.value.message_dict["identifier"] == [message]


def test_a_case_or_part_or_unsigned_material_is_not_filed(
    signed, material, case, box, histotechnologist
):
    for identifier in (signed.case.number, f"{signed.case.number}-A"):
        with pytest.raises(ValidationError) as error:
            file(histotechnologist, box, identifier)
        assert error.value.message_dict["identifier"] == [services.NOT_MATERIAL]
    unsigned = slide_label(case.number, material.part.designator, 1, 1)
    with pytest.raises(ValidationError) as error:
        file(histotechnologist, box, unsigned)
    assert "not signed out" in error.value.message_dict["identifier"][0]
    assert not Filing.objects.exists() and not events(services.ITEM_FILED)


def test_a_rejected_slide_is_not_filed(slide_case, signer, histotechnologist, box, he):
    from reports.tests.conftest import sign

    case, slide = slide_case
    [extra] = cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(slide.block_id, 2, 1)],
        kind="initial",
        stain=he.pk,
    )
    reject_slide(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=extra.pk,
        expected_revision=extra.revision,
        reason="Folded section",
        to_cut_again=False,
    )
    sign(signer, case)
    part = slide.part
    identifier = slide_label(case.number, part.designator, slide.block.number, extra.number)
    with pytest.raises(ValidationError) as error:
        file(histotechnologist, box, identifier)
    assert error.value.message_dict["identifier"] == [f"{identifier} is rejected: it is not filed."]


def test_a_missing_box_is_refused(signed, histotechnologist):
    with pytest.raises(ValidationError) as error:
        services.file_item(actor=histotechnologist, box_id=987654, identifier=signed.block_id)
    assert error.value.messages == [services.BOX_MISSING]


def test_moving_a_box_records_its_position_with_a_reason(box, supervisor):
    moved = services.move_box(
        actor=supervisor,
        box_id=box.pk,
        expected_revision=1,
        room=" Archive room C ",
        cabinet="Block cabinet 1",
        drawer="",
        reason="Archive reorganized",
    )
    assert (moved.room, moved.drawer, moved.revision) == ("Archive room C", "", 2)
    [event] = events(services.BOX_MOVED)
    assert event.before["room"] == "Archive room A" and event.after["room"] == "Archive room C"
    assert event.reason == "Archive reorganized"
    arguments = dict(
        actor=supervisor,
        box_id=box.pk,
        room="Archive room D",
        cabinet="C",
        drawer="",
        reason="Again",
    )
    with pytest.raises(ValidationError) as error:
        services.move_box(expected_revision=1, **arguments)
    assert error.value.messages == [services.BOX_CHANGED]
    with pytest.raises(ValidationError) as error:
        services.move_box(
            **{**arguments, "room": "Archive room C", "cabinet": "Block cabinet 1"},
            expected_revision=2,
        )
    assert error.value.messages == [services.SAME_PLACE]
    with pytest.raises(ValidationError) as error:
        services.move_box(**{**arguments, "reason": "  "}, expected_revision=2)
    assert "reason" in error.value.message_dict


def test_removing_an_item_ends_its_filing_with_the_reason(signed, box, histotechnologist):
    filing = file(histotechnologist, box, signed.block_id).filing
    removed = services.remove_item(
        actor=histotechnologist, box_id=box.pk, filing_id=filing.pk, reason="Filed in error"
    )
    assert removed.ended_at and removed.removal_reason == "Filed in error"
    [event] = events(services.ITEM_REMOVED)
    assert event.before["block"] == signed.block.pk and event.reason == "Filed in error"
    with pytest.raises(ValidationError) as error:
        services.remove_item(
            actor=histotechnologist, box_id=box.pk, filing_id=filing.pk, reason="Again"
        )
    assert error.value.messages == [services.FILING_CHANGED]
    # Filed again afterwards: a new filing, the removed one kept as it was.
    again = file(histotechnologist, box, signed.block_id)
    assert not again.already and again.filing.previous_id is None


def test_the_database_keeps_boxes_and_filings(signed, box, histotechnologist):
    filing = file(histotechnologist, box, signed.block_id).filing
    for statement in (
        lambda: Filing.objects.filter(pk=filing.pk).delete(),
        lambda: Box.objects.filter(pk=box.pk).delete(),
        lambda: Box.objects.filter(pk=box.pk).update(code="BOX-777"),
        lambda: Filing.objects.filter(pk=filing.pk).update(box=box, block=None),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            statement()
    services.remove_item(actor=histotechnologist, box_id=box.pk, filing_id=filing.pk, reason="X")
    with pytest.raises(IntegrityError), transaction.atomic():
        Filing.objects.filter(pk=filing.pk).update(removal_reason="Changed")


def test_a_removal_names_its_own_box(signed, box, other_box, histotechnologist):
    filing = file(histotechnologist, box, signed.block_id).filing
    with pytest.raises(ValidationError) as error:
        services.remove_item(
            actor=histotechnologist, box_id=other_box.pk, filing_id=filing.pk, reason="Wrong box"
        )
    assert error.value.messages == [services.FILING_CHANGED]
    filing.refresh_from_db()
    assert filing.is_open


def test_an_item_out_on_a_send_out_is_not_filed_and_shows_out_once_filed(
    signed, box, histotechnologist, supervisor
):
    from archive.selectors import OUT, find
    from referrals import dispatch
    from referrals.tests.test_dispatch import outside as make_outside
    from referrals.tests.test_dispatch import sending

    file(histotechnologist, box, signed.block_id)
    laboratory = make_outside.__wrapped__(supervisor)
    dispatch.send(**sending(supervisor, signed.case, laboratory, signed.block, signed.slide))
    with pytest.raises(ValidationError) as error:
        file(histotechnologist, box, signed.slide_id)
    assert "send-out" in error.value.message_dict["identifier"][0]
    rows = {row.item.identifier: row for row in find(histotechnologist, signed.case.number).rows}
    assert rows[signed.block_id].filing.box == box and rows[signed.block_id].status == OUT
    assert rows[signed.slide_id].filing is None and rows[signed.slide_id].status == ""
