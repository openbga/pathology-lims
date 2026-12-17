"""Following the list's own links must not move its entries as they record reads."""

import re
from datetime import timedelta
from html import unescape
from urllib.parse import parse_qs, urljoin, urlsplit

import pytest
from django.core import signing
from django.utils import timezone

from access_review import selectors, services
from access_review.models import Finding
from cases.tests.conftest import PASSWORD
from core.models import AccessKind, AccessRecord, AuditEvent

from .test_activity import read
from .test_pages import main, url

pytestmark = pytest.mark.django_db


def ids(response):
    return [row["id"] for row in response.context["page_obj"]]


def snapshot(response):
    (token,) = parse_qs(urlsplit(response.context["address"]).query)["snapshot"]
    assert f'name="snapshot" value="{token}"'.encode() in main(response)
    return token


@pytest.mark.confirmation
def test_two_pages_show_each_original_read_once_across_filters_and_a_refused_signature(
    client, reader, supervisor, patient
):
    originals = [read(supervisor, patient) for _ in range(50)]
    expected = [str(record.pk) for record in reversed(originals)]
    client.force_login(reader)
    page = url("patient", patient.pk)
    first = client.get(page, {"source": "read"})
    assert first.context["page_obj"].paginator.num_pages == 2
    token = snapshot(first)
    assert AccessRecord.objects.get(account=reader).kind == AccessKind.ACCESS
    link = re.search(rb'href="([^"]+)" rel="next"', main(first))
    path = urljoin(page, unescape(link[1].decode()))
    assert parse_qs(urlsplit(path).query)["snapshot"] == [token]
    assert patient.number not in path and patient.family_name not in path
    second = client.get(path)
    assert ids(first) + ids(second) == expected
    assert second.context["page_obj"].paginator.count == 50
    assert not second.context["page_obj"].has_next()
    assert snapshot(second) == token

    new = read(supervisor, patient)
    refused = client.post(
        second.context["address"],
        {
            "evidence": second.context["form"]["evidence"].value(),
            "findings": "Reviewed the morning rota.",
        },
    )
    assert refused.context["form"].has_error("confirm_password") and not Finding.objects.exists()
    assert ids(refused) == expected[25:] and snapshot(refused) == token
    invalid = client.get(page, {"snapshot": token, "source": "read", "date_from": "invalid"})
    assert invalid.context["filter_form"].errors and not invalid.context["page_obj"]
    assert f'name="snapshot" value="{token}"'.encode() in main(invalid)
    corrected = client.get(page, {"snapshot": token, "source": "read", "kind": "record"})
    assert corrected.context["page_obj"].paginator.count == 50
    assert all("snapshot=" in chip["remove_url"] for chip in corrected.context["active_filters"])
    cleared = client.get(corrected.context["clear_url"] + "&per_page=100")
    assert [row["id"] for row in cleared.context["page_obj"] if row["source"] == "read"] == expected

    latest = second.context["latest_url"]
    assert latest == f"{page}?source=read"
    assert f'href="{latest}"'.encode() in main(second)
    total = AccessRecord.objects.count()
    fresh = client.get(latest)
    assert fresh.context["page_obj"].paginator.count == total > 50
    assert str(new.pk) in ids(fresh) and snapshot(fresh) != token

    # The displayed second page still signs on its own list. Replacing its bound
    # upper limits with another valid token must not move the signature to a new list.
    posted = {
        "evidence": refused.context["form"]["evidence"].value(),
        "findings": "Reviewed the morning rota.",
        "confirm_password": PASSWORD,
    }
    newer = client.get(page, {"snapshot": snapshot(fresh), "source": "read", "page": 2})
    moved = client.post(newer.context["address"], posted)
    assert services.STALE.encode() in main(moved) and not Finding.objects.exists()
    assert client.post(refused.context["address"], posted).status_code == 302
    facts = selectors.signed_facts(reader, Finding.objects.get())
    assert facts["rows"] == second.context["facts"]["rows"]
    assert facts["scope"] == second.context["facts"]["scope"]


def test_new_uses_changes_and_backdated_reads_stay_outside_the_original_list(
    client, reader, supervisor, a_case, user_with_emergency, make_use, patient
):
    client.force_login(reader)
    read(supervisor, patient)
    make_use(user_with_emergency, a_case)
    response = client.get(url("workspace"))
    rows = response.context["facts"]["rows"]
    assert {row["source"] for row in rows} == {"read", "emergency", "change"}
    read(supervisor, patient, occurred_at=timezone.now() - timedelta(days=1))
    make_use(user_with_emergency, a_case, over=True)
    AuditEvent.objects.create(
        actor=supervisor,
        action="synthetic.change",
        object_type="patients.patient",
        object_id=str(patient.pk),
        before={},
        after={},
    )
    held = client.get(response.context["address"])
    assert held.context["facts"]["rows"] == rows
    fresh = client.get(response.context["latest_url"])
    assert len(fresh.context["facts"]["rows"]) == len(rows) + 3


def test_snapshot_is_bound_to_the_reviewer_and_report_and_expires(
    client, reader, viewer, patient, monkeypatch
):
    read(viewer, patient)
    client.force_login(reader)
    page = url("patient", patient.pk)
    token = snapshot(client.get(page))

    def refused(path, value):
        response = client.get(path, {"snapshot": value})
        assert response.status_code == 200
        assert b"could not be verified" in main(response)
        assert not response.context["page_obj"] and not response.context["form"]
        assert response.context["latest_url"] == path

    for invalid in (token + "x", [token, token], "5", "x" * 1000):
        refused(page, invalid)
    refused(url("workspace"), token)
    client.force_login(viewer)
    refused(page, token)
    client.force_login(reader)
    monkeypatch.setattr(signing.TimestampSigner, "timestamp", lambda self: "1")
    expired = snapshot(client.get(page))
    refused(page, expired)


@pytest.mark.parametrize("expired", [True, False])
def test_latest_activity_keeps_valid_filters_when_the_list_cannot_be_reused(
    client, reader, reviewer, supervisor, patient, monkeypatch, expired
):
    keep = read(supervisor, patient)
    read(supervisor, patient, kind=AccessKind.FILE)
    read(reader, patient)
    client.force_login(reader)
    report = url("patient", patient.pk)
    filters = {"source": "read", "person": str(supervisor.pk), "kind": "record"}
    with monkeypatch.context() as patch:
        if expired:
            patch.setattr(signing.TimestampSigner, "timestamp", lambda self: "1")
        token = snapshot(client.get(report, filters))
    params = filters | {"snapshot": token if expired else token + "x", "page": 2}
    stale = client.get(report, params)
    assert b"could not be verified" in main(stale)
    assert not stale.context["page_obj"] and not stale.context["form"]
    latest = stale.context["latest_url"]
    assert urlsplit(latest).path == report
    assert parse_qs(urlsplit(latest).query) == {key: [value] for key, value in filters.items()}
    assert f'href="{latest}"'.encode() in main(stale).replace(b"&amp;", b"&")
    fresh = client.get(latest)
    assert fresh.context["page_obj"].number == 1 and ids(fresh) == [str(keep.pk)]

    invalid = client.get(report, params | {"kind": "invalid"})
    assert invalid.context["filter_form"].has_error("kind")
    assert not invalid.context["page_obj"] and not invalid.context["form"]
    assert not invalid.context["latest_url"] and b">Latest activity</a>" not in main(invalid)
    assert b"Correct the filters and select Apply" in main(invalid)
    client.force_login(reviewer)
    assert client.get(latest).status_code == 403
