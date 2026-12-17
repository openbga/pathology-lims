"""Supervisor setup uses the shared catalog history and stale-revision checks."""

from django.urls import reverse

from requisitions.models import DeficiencyReason


def test_reason_setup_roles_and_retirement_history(client, keeper, reader, portal_user):
    create = reverse("catalog:deficiency-reason-create")
    listing = reverse("catalog:deficiency-reason-list")
    client.force_login(reader)
    assert client.get(listing).status_code == 200
    assert create.encode() not in client.get(listing).content
    assert (
        client.post(create, {"name": "Missing requisition", "code": "MISSING"}).status_code == 403
    )
    client.force_login(portal_user)
    assert client.get(listing).status_code == 403
    client.force_login(keeper)
    created = client.post(create, {"name": "Missing requisition", "code": "req-missing"})
    assert created.status_code == 302
    reason = DeficiencyReason.objects.get()
    edit = reverse("catalog:deficiency-reason-edit", args=[reason.pk])
    post = {
        "name": "Requisition missing",
        "expected_revision": reason.revision,
        "reason": "Retired at the synthetic laboratory.",
    }
    assert client.post(edit, post).status_code == 302
    reason.refresh_from_db()
    assert not reason.is_active and reason.code == "REQ-MISSING" and reason.revision == 2
    assert b"Retired at the synthetic laboratory." in client.get(created.url).content
    stale = client.post(edit, {**post, "name": "Changed from an old page", "is_active": "on"})
    assert stale.status_code == 200
    assert b"Changed from an old page" in stale.content
    assert stale.context["form"].non_field_errors()
    assert b"Requisition missing" in client.get(listing, {"active": "no"}).content
