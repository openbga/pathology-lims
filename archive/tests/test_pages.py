"""The Archive pages, the case page's Archive panel and the filing, move and removal forms."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from archive import services
from archive.models import Box, Filing
from core.models import AccessKind, AccessRecord

pytestmark = pytest.mark.django_db

BOXES = reverse("archive:boxes")
FIND = reverse("archive:find")


def box_url(box):
    return reverse("archive:box", args=[box.pk])


def case_noted(user, case):
    return AccessRecord.objects.filter(
        account=user, kind=AccessKind.RECORD, object_type="cases.case", object_id=str(case.pk)
    ).exists()


def panel(response):
    shown = [
        extra["panel"]
        for extra in response.context["case_panels"]
        if extra["template"] == "archive/_case_panel.html"
    ]
    return shown[0] if shown else None


def test_every_staff_role_reads_the_archive_and_only_filers_change_it(
    client, box, pathologist, portal_user
):
    assert client.get(BOXES).status_code == 302
    client.force_login(portal_user)
    assert client.get(BOXES).status_code == 403
    assert client.get(box_url(box)).status_code == 403
    client.force_login(pathologist)
    response = client.get(BOXES)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert b"BOX-001" in response.content and b"Archive room A" in response.content
    assert f'href="{reverse("archive:box-create")}"'.encode() not in response.content
    page = client.get(box_url(box))
    assert page.status_code == 200 and page.context["form"] is None
    assert f'href="{reverse("archive:box-move", args=[box.pk])}"'.encode() not in page.content
    for url in (reverse("archive:box-create"), reverse("archive:box-move", args=[box.pk])):
        assert client.get(url).status_code == 403
    assert client.post(box_url(box), {"identifier": "S26-000001-A1"}).status_code == 403
    assert client.get(FIND).status_code == 200


def test_a_filer_adds_a_box_and_scans_items_into_it(client, signed, histotechnologist):
    client.force_login(histotechnologist)
    response = client.post(
        reverse("archive:box-create"),
        {"code": "blk-7", "room": "Archive room A", "cabinet": "Cabinet 2", "drawer": ""},
    )
    box = Box.objects.get(code="BLK-7")
    assert response.status_code == 302 and response["Location"] == box_url(box)
    page = client.get(box_url(box))
    assert page["Permissions-Policy"].count("camera=(self)") == 1
    assert b"Nothing filed in this box" in page.content

    response = client.post(box_url(box), {"identifier": signed.block_id}, follow=True)
    assert f"{signed.block_id} filed.".encode() in response.content
    response = client.post(box_url(box), {"identifier": signed.slide_id}, follow=True)
    contents = response.context["page"].contents
    assert {row.item.identifier for row in contents} == {signed.block_id, signed.slide_id}
    assert case_noted(histotechnologist, signed.case)
    response = client.post(box_url(box), {"identifier": signed.block_id}, follow=True)
    assert b"is already filed in box BLK-7" in response.content


def test_a_refused_scan_names_the_problem_with_an_empty_field(
    client, case, material, box, histotechnologist
):
    client.force_login(histotechnologist)
    response = client.post(box_url(box), {"identifier": f"{case.number}-A1"})
    assert response.status_code == 200
    assert b"not signed out" in response.content
    assert response.context["form"]["identifier"].value() in (None, "")
    widget = response.context["form"].fields["identifier"].widget
    assert widget.attrs["aria-invalid"] == "true"
    assert client.post(box_url(box), {"identifier": "nothing"}).context["problem"] == (
        services.UNKNOWN
    )
    assert not Filing.objects.exists()
    assert client.post(reverse("archive:box", args=[98765]), {"identifier": "X"}).status_code == (
        404
    )


def test_find_shows_where_each_block_and_slide_of_a_case_is_filed(
    client, signed, box, histotechnologist, pathologist
):
    services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.block_id)
    client.force_login(pathologist)
    response = client.post(FIND, {"identifier": signed.case.number})
    found = response.context["found"]
    rows = {row.item.identifier: row for row in found.rows}
    assert set(rows) == {signed.block_id, signed.slide_id}
    assert rows[signed.block_id].filing.box == box and rows[signed.slide_id].filing is None
    assert b"Archive room A \xc2\xb7 Block cabinet 1 \xc2\xb7 Drawer 2" in response.content
    assert b"Not filed" in response.content
    assert case_noted(pathologist, signed.case)
    response = client.post(FIND, {"identifier": signed.slide_id})
    assert [row.item.identifier for row in response.context["found"].rows] == [signed.slide_id]
    response = client.post(FIND, {"identifier": "S26-999999"})
    assert response.context["found"] is None and b"No case, part, block or slide" in (
        response.content
    )


def test_the_case_page_shows_the_archive_panel_once_signed_out(
    client, signed, case, material, box, histotechnologist
):
    services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.slide_id)
    client.force_login(histotechnologist)
    shown = panel(client.get(reverse("cases:detail", args=[signed.case.pk])))
    assert shown.signed_out and shown.can_file
    rows = {row.item.identifier: row for row in shown.rows}
    assert rows[signed.slide_id].filing.box == box and rows[signed.block_id].filing is None
    assert panel(client.get(reverse("cases:detail", args=[case.pk]))) is None


def test_the_panel_shows_on_a_case_not_signed_out_while_something_of_it_is_filed(
    client, case, material, box, histotechnologist
):
    from histology.models import Block

    block = Block.objects.filter(part__case=case).first()
    Filing.objects.create(box=box, block=block, filed_by=histotechnologist)
    client.force_login(histotechnologist)
    shown = panel(client.get(reverse("cases:detail", args=[case.pk])))
    assert shown is not None and not shown.signed_out
    assert [row.filing.box for row in shown.rows if row.filing] == [box]


def test_moving_a_box_from_its_page_keeps_the_typing_on_a_stale_form(client, box, supervisor):
    client.force_login(supervisor)
    url = reverse("archive:box-move", args=[box.pk])
    page = client.get(url)
    assert page.context["form"].initial["room"] == "Archive room A"
    form = {
        "expected_revision": "1",
        "room": "Archive room B",
        "cabinet": "Block cabinet 1",
        "drawer": "Drawer 2",
        "reason": "Archive reorganized",
    }
    response = client.post(url, form)
    assert response.status_code == 302 and response["Location"] == box_url(box)
    page = client.get(box_url(box))
    assert b"Box moved" in page.content and b"Archive reorganized" in page.content
    response = client.post(url, {**form, "room": "Archive room C"})
    assert (
        response.status_code == 200
        and services.BOX_CHANGED in response.context["form"].non_field_errors()
    )
    assert response.context["form"]["room"].value() == "Archive room C"


def test_removing_an_item_from_its_box_lists_it_with_the_reason(
    client, signed, box, histotechnologist
):
    filing = services.file_item(
        actor=histotechnologist, box_id=box.pk, identifier=signed.block_id
    ).filing
    client.force_login(histotechnologist)
    url = reverse("archive:remove", args=[box.pk, filing.pk])
    assert client.get(url).status_code == 200
    response = client.post(url, {"reason": "Filed in error"})
    assert response.status_code == 302
    page = client.get(box_url(box))
    [left] = page.context["page"].left
    assert (
        left.item.identifier == signed.block_id and left.filing.removal_reason == "Filed in error"
    )
    again = client.get(url)
    assert again.context["blocked"] and again.context["form"] is None
    assert client.get(reverse("archive:remove", args=[box.pk, 98765])).status_code == 404


def test_the_box_list_and_page_keep_their_query_budget(client, signed, box, histotechnologist):
    client.force_login(histotechnologist)
    services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.slide_id)
    with CaptureQueriesContext(connection) as small:
        assert client.get(box_url(box)).status_code == 200
    with CaptureQueriesContext(connection) as small_list:
        assert client.get(BOXES).status_code == 200
    services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.block_id)
    for index in range(2, 12):
        services.create_box(actor=histotechnologist, code=f"BOX-{index:03d}", room="R", cabinet="C")
    with CaptureQueriesContext(connection) as large:
        assert client.get(box_url(box)).status_code == 200
    with CaptureQueriesContext(connection) as large_list:
        assert client.get(BOXES).status_code == 200
    assert len(large) <= len(small) + 1  # the blocks' query, once there is a block
    assert len(large_list) <= len(small_list)


def test_a_refused_scan_of_another_case_leaves_an_access_record(
    client, case, material, box, histotechnologist
):
    client.force_login(histotechnologist)
    response = client.post(box_url(box), {"identifier": f"{case.number}-A1"})
    assert b"not signed out" in response.content
    assert case_noted(histotechnologist, case)


def test_a_scan_posting_two_identifiers_notes_no_case(
    client, case, material, box, histotechnologist
):
    client.force_login(histotechnologist)
    identifier = f"{case.number}-A1"
    response = client.post(box_url(box), {"identifier": [identifier, identifier]})
    assert response.status_code == 200 and response.context["problem"] == services.UNKNOWN
    assert not case_noted(histotechnologist, case)


def test_the_box_list_keeps_its_query_budget_past_one_page(client, histotechnologist):
    client.force_login(histotechnologist)
    services.create_box(actor=histotechnologist, code="BOX-000", room="R", cabinet="C")
    with CaptureQueriesContext(connection) as small:
        assert client.get(BOXES).status_code == 200
    for index in range(1, 31):
        services.create_box(actor=histotechnologist, code=f"BOX-{index:03d}", room="R", cabinet="C")
    with CaptureQueriesContext(connection) as large:
        response = client.get(BOXES)
    assert response.context["page_obj"].paginator.count == 31
    assert len(large) <= len(small)
