"""Final verification of the disabled admin route and strict link chronology."""

from datetime import timedelta

import pytest
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import resolve, reverse

from accounts.models import SingleSignOnLink

from .test_verify_sso_deployment import ADMIN, ISSUER, database_clock
from .test_verify_sso_deployment import auth_browser as auth_browser

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("auth_browser", ["waiting-for-enrolment", "compromised"], indirect=True)
def test_sso_09_compares_disabled_admin_with_a_nonexistent_admin_address(auth_browser, make_user):
    browser, account_id = auth_browser
    missing = "/admin/unregistered-example-review-module/"
    match = resolve(missing)
    assert match.url_name is None
    assert match.func.__name__ == "catch_all_view"
    # Prove this really is a missing admin page when a user is free of either hold.
    ordinary = make_user("unheld-example-owner", "admin", is_staff=True, is_superuser=True)
    TOTP.activate(ordinary, generate_totp_secret())
    unheld = Client()
    unheld.force_login(ordinary)
    assert unheld.get(reverse("dashboard"), secure=True).status_code == 200
    assert unheld.get(missing, secure=True).status_code == 404
    disabled = reverse(ADMIN, args=[account_id])

    hold = browser.get(reverse("dashboard"), secure=True)["Location"]
    missing_get = browser.get(missing, secure=True)
    assert (missing_get.status_code, missing_get["Location"]) == (302, hold)
    assert browser.post(missing, secure=True).status_code == 403

    # Ruled (SSO-09): the disabled address returns 404 even while the session is held.
    for method in ("GET", "HEAD", "POST", "OPTIONS", "PUT", "PATCH", "DELETE"):
        actual = browser.generic(method, disabled, secure=True)
        assert (actual.status_code, actual.get("Location")) == (404, None)


@pytest.mark.parametrize("field", ["unlinked_at", "last_used_at"])
def test_sso_15_rejects_an_insert_one_microsecond_before_link_start(staff, field):
    start = database_clock()
    data = {"user": staff, "issuer": ISSUER, "subject": "date-insert", "linked_at": start}
    early = start - timedelta(microseconds=1)
    with pytest.raises(IntegrityError, match="single_sign_on_dates_in_order"), transaction.atomic():
        SingleSignOnLink.objects.create(**data, **{field: early})
    assert not SingleSignOnLink.objects.exists()
    row = SingleSignOnLink.objects.create(**data, **{field: start})
    assert getattr(row, field) == row.linked_at == start


def test_sso_15_rejects_a_last_use_one_microsecond_before_link_start(staff):
    link = SingleSignOnLink.objects.create(user=staff, issuer=ISSUER, subject="date-update")
    rows = SingleSignOnLink.objects.filter(pk=link.pk)
    with pytest.raises(IntegrityError, match="single_sign_on_dates_in_order"), transaction.atomic():
        rows.update(last_used_at=link.linked_at - timedelta(microseconds=1))
    link.refresh_from_db()
    assert link.last_used_at is None
    rows.update(last_used_at=link.linked_at)
    link.refresh_from_db()
    assert link.last_used_at == link.linked_at
