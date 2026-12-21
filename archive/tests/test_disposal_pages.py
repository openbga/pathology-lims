"""The Disposals pages: the list, Due for disposal, authorizing, one disposal, recording and
cancelling it."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from archive import disposals, services
from archive.models import Disposal, Filing
from retention.services import place_hold

from .test_disposals import METHOD, authorize, today
from .test_loan_pages import listed, noted

pytestmark = pytest.mark.django_db

DISPOSALS = reverse("archive:disposals")
DUE = reverse("archive:disposal-due")
NEW = reverse("archive:disposal-authorize")


@pytest.fixture
def received():
    """A receipt ten days ago, so material kept one day from collection is past its date."""
    return timezone.now() - datetime.timedelta(days=10)


def url(disposal, name="archive:disposal"):
    return reverse(name, args=[disposal.pk])


def test_every_staff_role_reads_disposals_and_only_the_grant_and_filers_change_them(
    client, signed, due_rules, authorizer, pathologist, portal_user, supervisor
):
    disposal = authorize(authorizer, signed.case)
    assert client.get(DISPOSALS).status_code == 302
    client.force_login(portal_user)
    for address in (DISPOSALS, DUE, NEW, url(disposal)):
        assert client.get(address).status_code == 403
    client.force_login(pathologist)
    response = listed(client, DISPOSALS)
    assert f'href="{url(disposal)}"'.encode() in response.content
    assert f'href="{NEW}"'.encode() not in response.content
    page = client.get(url(disposal))
    assert page.status_code == 200 and METHOD.encode() in page.content
    assert signed.block_id.encode() in page.content
    assert noted(pathologist, signed.case)
    for name in ("archive:disposal-record", "archive:disposal-cancel"):
        assert f'href="{url(disposal, name)}"'.encode() not in page.content
        assert client.get(url(disposal, name)).status_code == 403
    assert client.get(NEW).status_code == 403
    # A supervisor records the disposal but, without the grant, neither authorizes nor cancels.
    client.force_login(supervisor)
    page = client.get(url(disposal))
    assert f'href="{url(disposal, "archive:disposal-record")}"'.encode() in page.content
    assert f'href="{url(disposal, "archive:disposal-cancel")}"'.encode() not in page.content
    assert client.get(NEW).status_code == 403
    assert client.get(reverse("archive:disposal", args=[98765])).status_code == 404


def test_the_due_list_offers_the_cases_and_an_authorizer_records_a_batch(
    client, signed, due_rules, authorizer, histotechnologist, box
):
    services.file_item(actor=histotechnologist, box_id=box.pk, identifier=signed.block_id)
    client.force_login(authorizer)
    response = listed(client, DUE)
    [row] = response.context["page_obj"]
    assert row.number == signed.case.number and (row.blocks, row.slides) == (1, 1)
    assert f'href="{NEW}"'.encode() in response.content
    assert listed(client, DUE, q="S99").context["page_obj"].paginator.count == 0

    form = client.get(NEW).context["form"]
    assert form["cases"].initial == [signed.case.pk]
    response = client.post(NEW, {"method": "  ", "cases": [signed.case.pk]})
    assert response.status_code == 200 and "method" in response.context["form"].errors
    response = client.post(NEW, {"method": METHOD, "cases": [signed.case.pk]})
    disposal = Disposal.objects.get()
    assert response.status_code == 302 and response["Location"] == url(disposal)
    assert listed(client, DUE).context["page_obj"].paginator.count == 0
    blocked = client.get(NEW)
    assert blocked.context["form"] is None
    assert blocked.context["blocked"] == "Nothing is due for disposal now."

    client.force_login(histotechnologist)
    page = client.get(url(disposal))
    assert page.context["page"].rows[0].filing.box == box
    record_url = url(disposal, "archive:disposal-record")
    form = client.get(record_url).context["form"]
    assert form["disposed_on"].initial == today()
    response = client.post(
        record_url,
        {"expected_revision": disposal.revision, "disposed_on": today().isoformat()},
    )
    assert response.status_code == 302 and response["Location"] == url(disposal)
    disposal.refresh_from_db()
    assert disposal.disposed_by == histotechnologist
    assert not Filing.objects.filter(ended_at__isnull=True).exists()
    page = client.get(url(disposal))
    assert page.context["page"].status == "disposed"
    assert f'href="{record_url}"'.encode() not in page.content
    blocked = client.get(record_url)
    assert blocked.context["form"] is None
    assert blocked.context["blocked"] == disposals.IS_RECORDED
    assert listed(client, DISPOSALS, status="disposed").context["page_obj"].paginator.count == 1
    assert listed(client, DISPOSALS, status="authorized").context["page_obj"].paginator.count == 0


def test_a_refused_record_and_a_stale_cancel_keep_the_typing(
    client, signed, due_rules, authorizer, supervisor
):
    disposal = authorize(authorizer, signed.case)
    place_hold(actor=supervisor, case_id=signed.case.pk, reason="Records request")
    client.force_login(authorizer)
    response = client.post(
        url(disposal, "archive:disposal-record"),
        {"expected_revision": disposal.revision, "disposed_on": today().isoformat()},
    )
    assert response.status_code == 200
    assert "No longer due for disposal" in response.content.decode()
    cancel = url(disposal, "archive:disposal-cancel")
    response = client.post(cancel, {"expected_revision": 7, "reason": "Records request"})
    assert response.status_code == 200
    assert disposals.DISPOSAL_CHANGED in response.context["form"].non_field_errors()
    assert response.context["form"]["reason"].value() == "Records request"
    response = client.post(
        cancel, {"expected_revision": disposal.revision, "reason": "Records request"}
    )
    assert response.status_code == 302
    page = client.get(url(disposal))
    assert page.context["page"].status == "cancelled" and b"Records request" in page.content


def test_the_pages_keep_their_query_budget(client, signed, due_rules, authorizer):
    disposal = authorize(authorizer, signed.case)
    client.force_login(authorizer)
    for address in (DISPOSALS, DUE, url(disposal)):
        client.get(address)
        with CaptureQueriesContext(connection) as queries:
            assert client.get(address).status_code == 200
        assert len(queries) <= 40, address
