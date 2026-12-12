"""Custody pages enforce scope, keep audit attribution, and redraw current evidence."""

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.seed import demo_cases
from cases.tests import issued
from core.models import AccessKind, AccessRecord, AuditEvent
from custody.events import RECORDED
from custody.evidence import STALE
from custody.models import Action, CustodyEvent, Location
from custody.seed import BENCH, EXAMPLE
from custody.tests.helpers import edit, location, move, scope
from histology.checking import reject_slide
from histology.microtomy import Cut, cut_slides

pytestmark = pytest.mark.django_db


def item_url(route, case, item):
    return reverse(f"custody:{route}", kwargs=scope(case, item))


def form_value(response, field):
    return response.context["form"][field].value()


def test_history_scope_role_and_access_notes(
    client, case, another_case, material, billing, clinic, make_user
):
    path = item_url("history", case, material.part)
    handover = item_url("handover", case, material.part)
    client.force_login(billing)
    result = client.get(path)
    assert result.status_code == 200
    assert result.context["number"] == case.number
    assert "patient_id" not in result.context
    assert b"No custody events yet" in result.content
    assert f'href="{handover}"'.encode() not in result.content
    assert "no-store" in result["Cache-Control"]
    assert list(
        AccessRecord.objects.filter(request_ref=result["X-Request-ID"]).values_list(
            "kind", "object_id"
        )
    ) == [(AccessKind.HISTORY, str(case.pk))]
    assert client.get(handover).status_code == 403
    assert client.post(handover, {}).status_code == 403
    wrong_case = client.get(item_url("history", another_case, material.part))
    assert wrong_case.status_code == 404
    assert not AccessRecord.objects.filter(request_ref=wrong_case["X-Request-ID"]).exists()
    for name, route in [
        ("list", path),
        ("handover", handover),
        ("locations", reverse("custody:location-list")),
    ]:
        assert client.get(route).status_code == (200 if name == "list" else 403)
    client.force_login(make_user("custody-portal", client=clinic))
    assert client.get(path).status_code == 403
    assert client.post(handover, {}).status_code == 403


def test_handling_and_correction_use_separate_evidence(
    client, case, material, supervisor, assistant
):
    bench = location(supervisor)
    path = item_url("history", case, material.slide)
    handling = item_url("handover", case, material.slide)
    correction = item_url("correct", case, material.slide)
    client.force_login(supervisor)
    form = client.get(handling, headers={"X-VR-Form": "1"})
    assert form.status_code == 200
    assert b"data-vr-form-page" in form.content and b"<!doctype html>" not in form.content
    data = {
        "token": form_value(form, "token"),
        "destination_id": bench.pk,
        "receiver_id": assistant.pk,
    }
    denied = client.post(correction, {**data, "reason": "Incorrect place."})
    assert denied.status_code == 200
    assert not CustodyEvent.objects.exists()
    for _ in range(2):
        saved = client.post(handling, data, headers={"X-VR-Form": "1"})
        assert saved.status_code == 204 and saved["HX-Redirect"] == path
    first = CustodyEvent.objects.get()
    assert first.action == Action.HANDED and first.received_by_id == assistant.pk
    form = client.get(correction)
    missing = client.post(
        correction, {"token": form_value(form, "token"), "reason": "Wrong place."}
    )
    assert missing.context["form"].has_error("destination_id", "required")
    saved = client.post(
        correction,
        {"token": form_value(form, "token"), "destination_id": 0, "reason": "Wrong place."},
    )
    assert saved.status_code == 302 and saved["Location"] == path
    last = CustodyEvent.objects.get(action=Action.CORRECTED)
    assert last.handled_at == first.handled_at
    assert last.handler_id == assistant.pk and last.actor_id == supervisor.pk
    assert last.destination_id is None
    assert AuditEvent.objects.filter(action=RECORDED).count() == 2
    history = client.get(path)
    assert f"Corrects event {first.pk}" in history.content.decode()
    assert b"Wrong place." in history.content
    assert b"Unknown" in history.content


def test_competing_handovers_require_review_of_the_updated_source(
    client, case, material, supervisor, assistant
):
    bench = location(supervisor)
    storage = location(supervisor, "STORAGE", "storage")
    client.force_login(supervisor)
    path = item_url("handover", case, material.block)
    current = client.get(path)
    token = form_value(current, "token")
    other = Client()
    other.force_login(assistant)
    other_token = form_value(other.get(path), "token")
    assert other.post(path, {"token": other_token, "destination_id": bench.pk}).status_code == 302
    stale = client.post(path, {"token": token, "destination_id": storage.pk})
    assert stale.status_code == 200
    assert STALE in stale.content.decode()
    assert bench.name.encode() in stale.content
    assert form_value(stale, "token") != token
    assert form_value(stale, "destination_id") in (None, "")
    assert CustodyEvent.objects.count() == 1
    supervisor.groups.clear()
    assert (
        client.post(
            path, {"token": form_value(stale, "token"), "destination_id": storage.pk}
        ).status_code
        == 403
    )


def test_empty_retired_rejected_and_closed_states(client, case, material, supervisor):
    client.force_login(supervisor)
    history_url = item_url("history", case, material.direct)
    handover_url = item_url("handover", case, material.direct)
    assert b"No active locations" in client.get(history_url).content
    assert client.get(handover_url).context["form"] is None
    bench = location(supervisor)
    move(supervisor, case, material.direct, bench)
    edit(supervisor, bench, is_active=False, name="Renamed synthetic bench")
    history = client.get(history_url)
    assert b"Renamed synthetic bench</span> (Retired)" in history.content
    assert b"Synthetic BENCH" in history.content
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=material.direct.pk,
        expected_revision=1,
        reason="Rejected for this example.",
        to_cut_again=False,
    )
    history = client.get(history_url)
    assert (
        b"Rejected" in history.content and f'href="{handover_url}"'.encode() not in history.content
    )
    assert client.get(handover_url).context["form"] is None
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason="Cancelled for this example.")
    history = client.get(history_url)
    assert b"Custody history is read-only" in history.content
    correction_url = item_url("correct", case, material.direct)
    assert f'href="{correction_url}"'.encode() not in history.content


def test_case_panel_links_every_item_with_bounded_queries(client, case, material, supervisor, he):
    client.force_login(supervisor)
    path = reverse("cases:detail", args=[case.pk])
    with CaptureQueriesContext(connection) as small:
        response = client.get(path)
        assert response.status_code == 200
    for item in (
        material.part,
        material.block,
        material.slide,
        material.uncut,
        material.aside,
        material.direct,
    ):
        assert item_url("history", case, item).encode() in response.content
    cut_slides(
        actor=supervisor,
        case_id=case.pk,
        cuts=[Cut(material.uncut.pk, 1, 30)],
        kind="initial",
        stain=he.pk,
    )
    with CaptureQueriesContext(connection) as large:
        assert client.get(path).status_code == 200
    assert len(large) <= len(small)


def test_location_editor_has_permanent_code_and_requires_a_fresh_revision(
    client, supervisor, histotechnologist
):
    list_url = reverse("custody:location-list")
    new = reverse("custody:location-create")
    client.force_login(histotechnologist)
    assert client.get(list_url).status_code == 403
    assert (
        client.post(
            new, {"code": "STORE", "name": "Synthetic Storage", "kind": "storage"}
        ).status_code
        == 403
    )
    client.force_login(supervisor)
    assert b"No locations yet" in client.get(list_url).content
    assert (
        client.post(
            new, {"code": " store ", "name": "Synthetic Storage", "kind": "storage"}
        ).status_code
        == 302
    )
    place = Location.objects.get()
    assert place.code == "STORE" and place.is_active
    path = reverse("custody:location-edit", args=[place.pk])
    form = client.get(path)
    assert "code" not in form.context["form"].fields
    revision = form_value(form, "expected_revision")
    edit(supervisor, place, name="Changed while the editor was open")
    stale = client.post(
        path,
        {
            "expected_revision": revision,
            "name": "Stale proposal",
            "kind": "bench",
            "reason": "Test retirement.",
        },
    )
    assert stale.status_code == 200
    assert b"Reload location" in stale.content and b"Stale proposal" in stale.content
    assert form_value(stale, "expected_revision") == str(revision)
    place.refresh_from_db()
    assert place.name == "Changed while the editor was open" and place.is_active
    form = client.get(path)
    saved = client.post(
        path,
        {
            "expected_revision": form_value(form, "expected_revision"),
            "name": place.name,
            "kind": place.kind,
            "reason": "Test retirement.",
        },
    )
    assert saved.status_code == 302
    place.refresh_from_db()
    assert not place.is_active
    assert place.code.encode() in client.get(list_url, {"active": "no"}).content
    assert place.code.encode() not in client.get(list_url, {"active": "yes"}).content


def test_demo_seed_does_not_restore_visitor_changes(monkeypatch):
    from django.core.management import call_command

    from accounts.models import User

    monkeypatch.setenv("DEMO_PASSWORD", "synthetic-local-test-only")
    call_command("seed_demo", verbosity=0)
    bench = Location.objects.get(code=BENCH)
    case = demo_cases([EXAMPLE])[EXAMPLE]
    part = case.parts.order_by("sequence").first()
    initial = CustodyEvent.objects.get(case_id=case.pk, kind="part", item_id=part.pk)
    assert initial.destination.location == bench
    supervisor = User.objects.get(username="demo_supervisor")
    edit(supervisor, bench, name="Renamed during demo", is_active=False)
    cabinet = Location.objects.get(code="DEMO-CABINET")
    moved = move(supervisor, case, part, cabinet)
    call_command("seed_demo", verbosity=0)
    bench.refresh_from_db()
    assert bench.name == "Renamed during demo" and not bench.is_active
    assert list(
        CustodyEvent.objects.filter(case_id=case.pk, kind="part", item_id=part.pk)
        .order_by("pk")
        .values_list("pk", flat=True)
    ) == [initial.pk, moved.pk]


def test_correct_handler_with_no_active_locations(client, case, material, supervisor, assistant):
    shelf = location(supervisor)
    first = move(supervisor, case, material.block, shelf)
    retired = edit(supervisor, shelf, is_active=False)
    other = edit(supervisor, location(supervisor, "OTHER"), is_active=False)
    client.force_login(supervisor)
    path = item_url("history", case, material.block)
    correction = item_url("correct", case, material.block)
    history = client.get(path)
    assert b"You can still correct the last handling entry." in history.content
    assert f'href="{correction}"'.encode() in history.content
    assert client.get(item_url("handover", case, material.block)).context["form"] is None
    form = client.get(correction)
    assert list(form.context["form"].fields["destination_id"].widget.choices) == [
        ("", "Choose a location"),
        (retired.pk, "Keep current location"),
        (0, "Unknown"),
    ]
    assert form_value(form, "destination_id") == retired.pk
    data = dict(
        token=form_value(form, "token"),
        destination_id=retired.pk,
        receiver_id=assistant.pk,
        reason="Corrected the handler.",
    )
    missing = client.post(correction, data | dict(reason=""))
    assert missing.context["form"].has_error("reason", "required")
    assert int(form_value(missing, "destination_id")) == retired.pk
    assert int(form_value(missing, "receiver_id")) == assistant.pk
    rejected = client.post(correction, data | dict(destination_id=other.pk))
    assert rejected.context["form"].has_error("destination_id")
    assert CustodyEvent.objects.get() == first
    saved = client.post(correction, data)
    assert saved.status_code == 302 and saved["Location"] == path
    last = CustodyEvent.objects.get(action=Action.CORRECTED)
    assert last.destination_id == last.source_id == retired.revisions.get(revision=2).pk
    assert last.handled_at == first.handled_at and last.handler == assistant
    assert last.reason == data["reason"]
    assert AuditEvent.objects.get(action=RECORDED, object_id=last.pk).actor == supervisor
