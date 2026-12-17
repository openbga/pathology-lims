from urllib.parse import urlencode

import pytest
from django.urls import reverse

from cases.tests.issued import cancel_case
from core.concurrency import one_reading
from core.models import AccessKind, AccessRecord
from custody.models import CustodyEvent
from custody.tests.helpers import location
from histology.services import withdraw_block
from processing import selectors, views
from processing.models import Attempt, Embedding, End, Expected, Member, Run
from processing.tests.helpers import scan, start

pytestmark = pytest.mark.django_db


def url(name, *args):
    return reverse(f"processing:{name}", args=args)


def confirmed(response):
    return response.context["form"].initial


def test_review_has_only_selected_cassettes_across_cases_and_requires_confirmation(
    client, histotechnologist, material, other_block
):
    client.force_login(histotechnologist)
    address = url("start")
    fields = {
        "processor": "Example processor",
        "program": "Example program",
        "block_ids": [other_block.pk, material.block.pk],
    }
    entry = client.get(address, headers={"X-VR-Form": "1"})
    assert entry.status_code == 200 and b"processing-cassettes" in entry.content
    review = client.post(address, fields)
    assert review.status_code == 200 and not Run.objects.exists()
    assert {row.item.pk for row in review.context["review"].rows} == set(fields["block_ids"])
    payload = confirmed(review)
    sent_back = client.post(address, {**payload, "action": "edit"})
    assert sent_back.context["form"]["block_ids"].value() == payload["block_ids"]
    assert sent_back.context["review"] is None
    response = client.post(address, payload, headers={"X-VR-Form": "1"})
    pk = Run.objects.get().pk
    assert response.status_code == 204 and response["HX-Redirect"] == url("workspace", pk)
    assert client.post(address, payload)["Location"] == url("workspace", pk)
    assert set(Expected.objects.values_list("block_id", flat=True)) == set(fields["block_ids"])


def test_changed_start_returns_the_same_eligible_selection_for_another_confirmation(
    client, histotechnologist, supervisor, material
):
    client.force_login(histotechnologist)
    address = url("start")
    fields = {
        "processor": "Example processor",
        "program": "Example program",
        "block_ids": [material.block.pk],
    }
    stale = confirmed(client.post(address, fields))
    other = start(supervisor, material.block)
    scan(supervisor, other)
    response = client.post(address, stale)
    assert response.status_code == 200 and Run.objects.count() == 1
    assert b"The work changed." in response.content
    assert response.context["review"].rows[0].other_runs[0].run_id == other
    refreshed = confirmed(response)
    assert refreshed["token"] != stale["token"]
    assert client.post(address, refreshed).status_code == 302
    assert Run.objects.count() == 2


def test_scan_clears_typed_and_location_values_and_distinguishes_repeat_and_mismatch(
    client, histotechnologist, supervisor, material, other_block
):
    client.force_login(histotechnologist)
    bench = location(supervisor)
    pk = start(histotechnologist, material.block, material.uncut)
    address = url("workspace", pk)
    initial = client.get(address)
    assert "camera=(self)" in initial["Permissions-Policy"]
    assert "no-store" in initial["Cache-Control"]
    assert len(AccessRecord.objects.filter(kind=AccessKind.RECORD)) == 1
    scan_form = confirmed(initial)
    page = initial.context["page"]
    selected = initial.context["selected"]
    assert page.expected == 2 and page.next_id == selected.expected_id
    other_key = selectors.case_blocks(supervisor, other_block.part.case_id)[
        other_block.pk
    ].item.identifier
    mismatch = client.post(address, {**scan_form, "identifier": other_key, "location_id": bench.pk})
    assert mismatch.status_code == 200
    assert mismatch.context["result"].outcome == "mismatch"
    assert (
        selected.item.identifier.encode() in mismatch.content
        and other_key.encode() in mismatch.content
    )
    assert mismatch.context["form"]["identifier"].value() is None
    assert mismatch.context["form"]["location_id"].value() is None
    assert mismatch.context["selected"].expected_id == selected.expected_id
    request_records = AccessRecord.objects.filter(
        kind=AccessKind.RECORD, request_ref=mismatch.wsgi_request.request_id
    )
    assert sorted(request_records.values_list("object_id", flat=True)) == sorted(
        map(str, [selected.item.case_id, other_block.part.case_id])
    )
    assert not CustodyEvent.objects.filter(destination__isnull=False).exists()

    raw = "SYNTHETIC-PROHIBITED-SCAN-TEXT"
    unknown = client.post(address, {**confirmed(mismatch), "identifier": raw})
    assert raw.encode() not in unknown.content and b"No record found" in unknown.content
    assert unknown.context["form"]["identifier"].value() is None
    placement = {
        **confirmed(unknown),
        "identifier": selected.item.identifier,
        "location_id": bench.pk,
    }
    first = client.post(address, placement)
    assert first.context["page"].counted == 1
    assert first.context["form"]["location_id"].value() is None
    assert first.context["selected"].expected_id == page.rows[1].expected_id

    retry = client.post(address, placement)
    assert retry.context["result"].scan_id == first.context["result"].scan_id
    repeat_url = f"{address}?{urlencode({'cassette': selected.expected_id})}"
    repeat = client.get(repeat_url)
    assert repeat.context["form"]["location_id"].value() is None
    result = client.post(address, {**confirmed(repeat), "identifier": selected.item.identifier})
    assert result.context["result"].already
    assert b"Already counted" in result.content
    assert result.context["form"]["location_id"].value() is None
    assert Attempt.objects.count() == 4 and Member.objects.count() == 1
    assert not Embedding.objects.exists()
    assert (
        CustodyEvent.objects.filter(
            destination__location=bench, proposed_location_id=bench.pk
        ).count()
        == 1
    )


def test_stale_scan_close_confirmation_and_ended_history(
    client, histotechnologist, supervisor, material
):
    client.force_login(histotechnologist)
    pk = start(histotechnologist, material.block, material.uncut)
    workspace = url("workspace", pk)
    finish = url("end", pk)
    before = client.get(workspace)
    row = before.context["selected"]
    close_form = confirmed(client.get(finish))
    scan(supervisor, pk)
    stale_scan = client.post(workspace, {**confirmed(before), "identifier": row.item.identifier})
    assert stale_scan.context["result"].outcome == "stale"
    assert stale_scan.context["page"].counted == 1
    assert stale_scan.context["result_row"].scanned_by == supervisor.username

    changed = client.post(finish, close_form)
    assert changed.status_code == 200 and not End.objects.exists()
    assert changed.context["page"].missing == 1
    assert b"The work changed." in changed.content and b"Missing cassettes" in changed.content
    finish_payload = confirmed(changed)
    assert client.post(finish, finish_payload)["Location"] == workspace
    assert client.post(finish, finish_payload)["Location"] == workspace
    ended = client.get(workspace)
    assert ended.context["form"] is None and b"1 missing" in ended.content
    assert b"scan-form" not in ended.content and "camera=()" in ended["Permissions-Policy"]
    assert (
        client.post(
            workspace, {**confirmed(stale_scan), "identifier": row.item.identifier}
        ).status_code
        == 200
    )
    assert Attempt.objects.count() == 2 and End.objects.count() == 1


def test_withdrawn_roster_row_remains_visible_without_a_scan_control(
    client, histotechnologist, supervisor, case, material
):
    client.force_login(histotechnologist)
    pk = start(histotechnologist, material.uncut)
    address = url("workspace", pk)
    waiting = client.get(address)
    row = waiting.context["selected"]
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=material.uncut.pk,
        expected_revision=material.uncut.revision,
        reason="Synthetic correction",
    )
    stale = client.post(address, {**confirmed(waiting), "identifier": row.item.identifier})
    assert stale.context["page"].missing == 1
    assert stale.context["form"] is None
    assert b"Withdrawn" in stale.content and b"No eligible cassettes to scan" in stale.content
    assert row.item.identifier.encode() in stale.content
    assert client.post(url("end", pk), confirmed(client.get(url("end", pk)))).status_code == 302


@pytest.mark.parametrize("method", ["get", "post"])
def test_embedding_rechecks_the_role_before_reading_the_block(
    client, histotechnologist, billing, case, material, monkeypatch, method
):
    client.force_login(histotechnologist)
    address = url("embed", case.pk, material.block.pk)

    def lose_processing_role():
        # Keep case access but remove the processing role after the initial check.
        histotechnologist.groups.set(billing.groups.all())
        return one_reading()

    monkeypatch.setattr(views, "one_reading", lose_processing_role)
    response = getattr(client, method)(address)
    assert response.status_code == 403
    assert not AccessRecord.objects.filter(request_ref=response.wsgi_request.request_id).exists()
    assert not Embedding.objects.exists()
    history = client.get(reverse("cases:detail", args=[case.pk]))
    assert history.status_code == 200 and b"Processing and embedding" in history.content
    assert address.encode() not in history.content


def test_roles_separate_direct_work_and_case_history(
    client, billing, make_user, clinic, histotechnologist, case, material
):
    pk = start(histotechnologist, material.block)
    scan(histotechnologist, pk)
    embedding = url("embed", case.pk, material.block.pk)
    case_url = reverse("cases:detail", args=[case.pk])
    lookup = reverse("lookup", args=["processing-cassettes"])
    portal_user = make_user("example-portal", client=clinic)
    for user in (billing, portal_user):
        client.force_login(user)
        for address in [
            url("runs"),
            url("start"),
            url("workspace", pk),
            url("end", pk),
            embedding,
            lookup,
        ]:
            assert client.get(address).status_code == 403
        assert client.post(embedding, {}).status_code == 403
    client.force_login(histotechnologist)
    form = client.get(embedding)
    assert form.status_code == 200 and not Embedding.objects.exists()
    payload = confirmed(form)
    for _ in range(2):
        saved = client.post(embedding, payload)
        assert b"Embedding recorded" in saved.content
        assert histotechnologist.username.encode() in saved.content
    assert Embedding.objects.count() == 1

    client.force_login(billing)
    page = client.get(case_url)
    assert page.status_code == 200
    assert b"Processing and embedding" in page.content
    assert b"Counted in processing runs" in page.content
    assert url("workspace", pk).encode() not in page.content
    assert embedding.encode() not in page.content


def test_lookup_offers_full_ids_only_for_material_still_eligible(
    client, histotechnologist, supervisor, case, material, other_block
):
    client.force_login(histotechnologist)
    lookup = reverse("lookup", args=["processing-cassettes"])
    key = selectors.available(histotechnologist).get(pk=material.uncut.pk).identifier
    result = client.get(lookup, {"q": key}).json()
    assert result == {"results": [{"value": str(material.uncut.pk), "text": key}], "more": False}
    withdraw_block(
        actor=supervisor,
        case_id=case.pk,
        block_id=material.uncut.pk,
        expected_revision=material.uncut.revision,
        reason="Synthetic correction",
    )
    assert client.get(lookup, {"q": key}).json()["results"] == []
    assert client.get(lookup).json()["results"]
    assert other_block.pk in [int(row["value"]) for row in client.get(lookup).json()["results"]]


def test_embedding_confirmation_after_cancellation_returns_to_the_case(
    client, case, material, histotechnologist, supervisor
):
    client.force_login(histotechnologist)
    address = url("embed", case.pk, material.block.pk)
    seen = confirmed(client.get(address))
    cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    response = client.post(address, seen)
    assert response.status_code == 200 and b"Embedding unavailable" in response.content
    assert not Embedding.objects.exists()
    destination = reverse(
        "cases:detail", args=[case.pk], fragment=f"processing-block-{material.block.pk}"
    )
    assert response.context["return_url"] == destination
    assert response.content.count(f'href="{destination}"'.encode()) == 2
    assert b">Go to Case</a>" in response.content
    assert b">Go to Slides</a>" not in response.content
    preserved = client.get(destination)
    assert preserved.status_code == 200 and b"Processing and embedding" in preserved.content
    slides_link = reverse("histology:slides", args=[case.pk], fragment=f"block-{material.block.pk}")
    assert slides_link.encode() not in preserved.content


@pytest.mark.parametrize("action", ["edit", "confirm"])
@pytest.mark.parametrize("status", ["Withdrawn", "Cancelled"])
def test_reopening_a_roster_explains_why_a_cassette_became_unavailable(
    client, histotechnologist, supervisor, case, material, other_block, action, status
):
    client.force_login(histotechnologist)
    address = url("start")
    fields = {
        "processor": "Example processor",
        "program": "Example program",
        "block_ids": [other_block.pk, material.uncut.pk],
    }
    review = client.post(address, fields)
    affected = next(
        row.item for row in review.context["review"].rows if row.item.pk == material.uncut.pk
    )
    if status == "Withdrawn":
        withdraw_block(
            actor=supervisor,
            case_id=case.pk,
            block_id=material.uncut.pk,
            expected_revision=material.uncut.revision,
            reason="Synthetic correction",
        )
    else:
        cancel_case(actor=supervisor, case_id=case.pk, reason="Synthetic duplicate.")
    payload = confirmed(review)
    if action == "edit":
        payload = {**payload, "action": "edit"}
    edited = client.post(address, payload)
    assert edited.status_code == 200
    assert edited.context["form"]["block_ids"].value() == [other_block.pk]
    assert affected.identifier.encode() in edited.content
    assert status.encode() in edited.content
    assert edited.context["review"] is None
    assert "token" not in edited.context["form"].fields
    assert not edited.context["inaccessible"]
    assert set(
        AccessRecord.objects.filter(
            kind=AccessKind.RECORD, request_ref=edited.wsgi_request.request_id
        ).values_list("object_id", flat=True)
    ) == {str(case.pk), str(other_block.part.case_id)}
    assert not Run.objects.exists()
    revised = client.post(address, {**fields, "block_ids": [other_block.pk]})
    assert [row.item.pk for row in revised.context["review"].rows] == [other_block.pk]
    assert not Run.objects.exists()
    assert client.post(address, confirmed(revised)).status_code == 302
    assert list(Expected.objects.values_list("block_id", flat=True)) == [other_block.pk]


@pytest.mark.parametrize("action", ["edit", "confirm"])
def test_reopening_a_roster_hides_cassette_identifier_after_loss_of_access(
    client, histotechnologist, material, other_block, monkeypatch, action
):
    from cases import selectors as case_selectors

    client.force_login(histotechnologist)
    address = url("start")
    fields = {
        "processor": "Example processor",
        "program": "Example program",
        "block_ids": [other_block.pk, material.uncut.pk],
    }
    review = client.post(address, fields)
    hidden = next(
        row.item for row in review.context["review"].rows if row.item.pk == other_block.pk
    )
    unscoped = case_selectors.case_records

    def narrowed(user):
        return unscoped(user).exclude(pk=hidden.case_id)

    monkeypatch.setattr(case_selectors, "case_records", narrowed)
    monkeypatch.setattr(selectors, "case_records", narrowed)
    payload = confirmed(review)
    if action == "edit":
        payload = {**payload, "action": "edit"}
    edited = client.post(address, payload)
    assert edited.status_code == 200
    assert edited.context["review"] is None
    assert edited.context["form"]["block_ids"].value() == [material.uncut.pk]
    assert b"Some previously selected cassettes could not be opened." in edited.content
    assert hidden.identifier.encode() not in edited.content
    assert not AccessRecord.objects.filter(
        object_id=str(hidden.case_id), request_ref=edited.wsgi_request.request_id
    ).exists()
    assert not Run.objects.exists()
