"""Setup keeps the laboratory's remote sites: a code reports print, and a location that only those
who keep the list read."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from accounts.roles import ROLES
from catalog import services
from core.models import AuditEvent
from reports.models import RemoteSite

LOCATION = "1 Invented Lane, Exampleton"
FIELDS = {"code": " rs-02 ", "name": " Second home office ", "location": " 2 Invented Lane "}


@pytest.fixture
def site(keeper):
    return services.create_remote_site(
        actor=keeper, code="rs-01", name="Home office", location=LOCATION
    )


def events(site):
    return AuditEvent.objects.filter(
        object_type="reports.remotesite", object_id=str(site.pk)
    ).order_by("occurred_at", "pk")


def addresses(site):
    return {
        "list": reverse("catalog:remote-site-list"),
        "detail": reverse("catalog:remote-site-detail", args=[site.pk]),
        "create": reverse("catalog:remote-site-create"),
        "edit": reverse("catalog:remote-site-edit", args=[site.pk]),
    }


def edit(site, actor, *, revision=1, reason="Synthetic change.", **data):
    return services.update_remote_site(
        actor=actor, site_id=site.pk, expected_revision=revision, reason=reason, **data
    )


@pytest.mark.parametrize("role", [r for r in ROLES if r not in ("supervisor", "admin")])
def test_other_staff_do_not_read_or_change_the_list(client, make_user, site, role):
    account = make_user(f"remote-{role}", role)
    client.force_login(account)
    payload = {"name": "Changed", "location": LOCATION, "expected_revision": 1, "reason": "Edit."}
    for name, url in addresses(site).items():
        response = client.get(url)
        assert response.status_code == 403, name
        assert LOCATION not in response.content.decode()
    assert client.post(addresses(site)["create"], FIELDS).status_code == 403
    assert client.post(addresses(site)["edit"], payload).status_code == 403
    with pytest.raises(PermissionDenied):
        services.create_remote_site(actor=account, **FIELDS)
    with pytest.raises(PermissionDenied):
        edit(site, account, name="Changed")
    assert RemoteSite.objects.get().name == "Home office"
    assert events(site).count() == 1


def test_a_portal_account_does_not_read_or_change_the_list(client, portal_user, site):
    client.force_login(portal_user)
    for url in addresses(site).values():
        assert client.get(url).status_code == 403
        assert client.post(url, FIELDS).status_code in (403, 405)
    assert RemoteSite.objects.count() == 1


@pytest.mark.parametrize("role", ["supervisor", "admin"])
def test_keepers_add_edit_and_retire_a_site(client, make_user, site, role):
    account = make_user(f"remote-{role}", role)
    client.force_login(account)
    at = addresses(site)
    created = client.post(at["create"], FIELDS)
    new = RemoteSite.objects.get(code="RS-02")
    assert created.url == reverse("catalog:remote-site-detail", args=[new.pk])
    assert (new.name, new.location) == ("Second home office", "2 Invented Lane")
    assert (new.is_active, new.revision) == (True, 1)
    assert events(new).get().action == "remotesite.created"
    assert events(new).get().actor == account

    page = client.get(at["edit"])
    assert "code" not in page.context["form"].fields
    payload = {"name": "Home office", "location": "3 Invented Lane", "expected_revision": 1}
    refused = client.post(at["edit"], {**payload, "reason": " "})
    assert refused.context["form"].has_error("reason")
    assert client.post(at["edit"], {**payload, "reason": "Moved. Retire."}).url == at["detail"]
    site.refresh_from_db()
    assert (site.code, site.location, site.is_active) == ("RS-01", "3 Invented Lane", False)
    change = events(site).last()
    assert (change.actor, change.reason) == (account, "Moved. Retire.")
    assert (change.before["location"], change.after["location"]) == (LOCATION, "3 Invented Lane")

    stale = client.post(
        at["edit"], {**payload, "is_active": "on", "reason": "Old form.", "name": "Older"}
    )
    assert services.CHANGED[RemoteSite] in stale.context["form"].non_field_errors()
    assert b"Older" in stale.content
    assert list(client.get(at["list"], {"active": "no"}).context["page_obj"]) == [site]
    assert list(client.get(at["list"], {"q": "3 invented"}).context["page_obj"]) == [site]
    detail = client.get(at["detail"]).content.decode()
    assert "3 Invented Lane" in detail and "Moved. Retire." in detail


def test_a_site_needs_a_distinct_code_an_active_name_and_a_location(keeper, site):
    with pytest.raises(ValidationError, match="already exists"):
        services.create_remote_site(actor=keeper, code="RS-01", name="Other", location="Elsewhere")
    with pytest.raises(ValidationError, match="An active remote site already has this name"):
        services.create_remote_site(
            actor=keeper, code="RS-02", name="HOME OFFICE", location="Elsewhere"
        )
    for change in ({"code": "12 Example St"}, {"name": "  "}, {"location": "  "}):
        with pytest.raises(ValidationError) as error:
            services.create_remote_site(actor=keeper, **(FIELDS | change))
        assert set(error.value.message_dict) == set(change)
    with pytest.raises(ValidationError, match=services.CODE_FIXED):
        edit(site, keeper, code="RS-09")
    with pytest.raises(ValidationError, match=services.NO_CHANGE):
        edit(site, keeper, name="Home office")
    assert RemoteSite.objects.count() == events(site).count() == 1


def test_a_failed_audit_keeps_no_change(keeper, site, monkeypatch):
    def failing(**kwargs):
        raise RuntimeError("Synthetic audit failure")

    monkeypatch.setattr(services, "record_event", failing)
    with pytest.raises(RuntimeError):
        services.create_remote_site(actor=keeper, **FIELDS)
    with pytest.raises(RuntimeError):
        edit(site, keeper, name="Changed")
    assert list(RemoteSite.objects.values_list("code", "name", "revision")) == [
        ("RS-01", "Home office", 1)
    ]


def test_the_database_keeps_each_site_and_its_code(site):
    row = RemoteSite.objects.filter(pk=site.pk)
    for change in (
        {"code": "RS-09", "revision": 2},
        {"name": "Changed"},
        {"name": "Changed", "revision": 3},
        {"name": " ", "revision": 2},
        {"location": "", "revision": 2},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            row.update(**change)
    with pytest.raises(IntegrityError), transaction.atomic():
        row.delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        RemoteSite.objects.create(code="rs 2", name="Other", location="Elsewhere")
    site.refresh_from_db()
    assert (site.code, site.name, site.revision) == ("RS-01", "Home office", 1)


def test_an_unused_site_says_so_and_an_empty_list_explains_itself(client, keeper):
    client.force_login(keeper)
    empty = client.get(reverse("catalog:remote-site-list")).content.decode()
    assert "Reports print the site&#x27;s code." in empty
    site = services.create_remote_site(actor=keeper, **FIELDS)
    detail = client.get(addresses(site)["detail"])
    assert detail.context["users"] == []
    assert detail.status_code == client.get(addresses(site)["list"]).status_code == 200
