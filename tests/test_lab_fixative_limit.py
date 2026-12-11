"""The longest time in fixative before grossing on the laboratory profile: it starts empty, only the
admin role sets or clears it, with a reason, audited in the same transaction; a stale or unchanged
save is refused with the input kept; the database keeps it empty or from 1 to 720 hours; and every
staff role reads it on the profile."""

from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from accounts.models import User
from accounts.roles import ROLES
from clients.models import Client
from core import lab_profile
from core.concurrency import record_token
from core.models import AuditEvent, Lab

pytestmark = pytest.mark.django_db

ACTION = "lab.fixative_limit_changed"
URL = "lab-fixative-limit-edit"
OTHER_ROLES = [role for role in ROLES if role != "admin"]


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def lab():
    return Lab.objects.create(name="Example Reference Laboratory")


@pytest.fixture
def admin(staff):
    return staff("fixative-admin", "admin")


@pytest.fixture
def portal_account(db):
    return User.objects.create_user(
        "fixative-client",
        "fixative-client@example.invalid",
        "test-password-729!",
        client=Client.objects.create(name="Example Clinic"),
    )


def save(actor, hours, **kwargs):
    return lab_profile.save_fixative_limit(
        actor=actor, hours=hours, reason=kwargs.pop("reason", "Synthetic test policy."), **kwargs
    )


def stored():
    return Lab.objects.values_list("fixative_limit_hours", flat=True).get(pk=1)


def token(client):
    return client.get(reverse(URL)).context["form"]["original_state"].value()


# The service.


def test_it_starts_empty_and_the_reader_follows_it(db, admin):
    assert lab_profile.fixative_limit() is None  # no laboratory yet
    Lab.objects.create(name="Example Reference Laboratory")
    assert stored() is None and lab_profile.fixative_limit() is None
    save(admin, 48)
    assert lab_profile.fixative_limit() == 48


def test_only_the_admin_role_changes_it(lab, admin, staff, portal_account):
    for role in OTHER_ROLES:
        with pytest.raises(PermissionDenied):
            save(staff(f"fixative-{role}", role), 48)
    with pytest.raises(PermissionDenied):
        save(portal_account, 48)
    with pytest.raises(PermissionDenied):
        save(staff("fixative-no-role", "no-such-role"), 48)
    assert stored() is None and not AuditEvent.objects.exists()
    save(admin, 48)
    assert stored() == 48


def test_a_change_is_audited_with_before_after_and_reason(lab, admin):
    save(admin, 48, reason="  Synthetic grossing policy.  ")
    save(admin, 72)
    save(admin, None, reason="Synthetic policy withdrawn.")
    # Compared without their order: with the clock pinned (the suite's 01:30 and 23:30 UTC
    # runs) the three events carry the same time.
    events = list(AuditEvent.objects.filter(action=ACTION))
    triples = [
        (e.before["fixative_limit_hours"], e.after["fixative_limit_hours"], e.reason)
        for e in events
    ]
    assert sorted(triples, key=str) == sorted(
        [
            (None, 48, "Synthetic grossing policy."),
            (48, 72, "Synthetic test policy."),
            (72, None, "Synthetic policy withdrawn."),
        ],
        key=str,
    )
    assert all(e.actor == admin and e.object_type == "core.lab" for e in events)
    assert stored() is None  # cleared back to empty
    assert ACTION in lab_profile.PROFILE_ACTIONS
    assert {e.pk for e in lab_profile.history()} == {e.pk for e in events}


def test_the_change_and_its_audit_event_commit_together(lab, admin):
    with patch("core.lab_profile.record_event", side_effect=RuntimeError("audit failed")):
        with pytest.raises(RuntimeError):
            save(admin, 48)
    assert stored() is None and not AuditEvent.objects.exists()


def test_a_stale_save_is_refused(lab, admin):
    opened = record_token(lab)
    save(admin, 48)
    with pytest.raises(ValidationError, match="changed after you opened it"):
        save(admin, 72, expected_state=opened)
    assert stored() == 48
    save(admin, 72, expected_state=record_token(Lab.objects.get(pk=1)))
    assert stored() == 72


def test_a_save_that_changes_nothing_is_refused(lab, admin):
    with pytest.raises(ValidationError, match="Change at least one detail"):
        save(admin, None)
    save(admin, 48)
    with pytest.raises(ValidationError, match="Change at least one detail"):
        save(admin, 48)
    assert AuditEvent.objects.filter(action=ACTION).count() == 1


def test_a_reason_is_required(lab, admin):
    for reason in ("", "   ", None):
        with pytest.raises(ValidationError) as refused:
            save(admin, 48, reason=reason)
        assert "reason" in refused.value.error_dict
    assert stored() is None and not AuditEvent.objects.exists()


@pytest.mark.parametrize("hours", [1, 720])
def test_the_bounds_are_accepted(lab, admin, hours):
    save(admin, hours)
    assert stored() == hours


@pytest.mark.parametrize("hours", [0, -1, 721, True, False, 48.0, 1.5, "48", "", [48]])
def test_a_value_out_of_range_or_of_another_type_is_refused(lab, admin, hours):
    with pytest.raises(ValidationError) as refused:
        save(admin, hours)
    assert "fixative_limit_hours" in refused.value.error_dict
    assert stored() is None and not AuditEvent.objects.exists()


def test_without_a_laboratory_the_service_refuses(db, admin):
    with pytest.raises(ValidationError, match="not set up yet"):
        save(admin, 48)


@pytest.mark.parametrize("hours", [0, 721])
def test_the_database_refuses_a_value_out_of_range(lab, hours):
    with pytest.raises(IntegrityError), transaction.atomic():
        Lab.objects.filter(pk=1).update(fixative_limit_hours=hours)
    assert stored() is None


# The pages.


def test_every_staff_role_reads_it_and_only_the_admin_role_may_edit(
    client, lab, admin, staff, portal_account
):
    edit = reverse(URL)
    for role in ROLES:
        client.force_login(staff(f"fixative-reader-{role}", role))
        page = client.get(reverse("lab-profile"))
        text = page.content.decode()
        assert page.status_code == 200, role
        assert 'id="limits-heading"' in text and "Not set" in text
        assert (f'href="{edit}"' in text) == (role == "admin"), role
    save(admin, 48)
    for role in OTHER_ROLES:
        client.force_login(User.objects.get(username=f"fixative-reader-{role}"))
        assert "48 hours" in client.get(reverse("lab-profile")).content.decode(), role
        assert client.get(edit).status_code == 403, role
        refused = client.post(edit, {"fixative_limit_hours": "72", "reason": "Synthetic."})
        assert refused.status_code == 403, role
    client.force_login(portal_account)
    assert client.get(reverse("lab-profile")).status_code == 403
    assert client.get(edit).status_code == 403
    assert client.post(edit, {"fixative_limit_hours": "72", "reason": "x"}).status_code == 403
    client.logout()
    signed_out = client.get(edit)
    assert signed_out.status_code == 302 and reverse("account_login") in signed_out["Location"]
    assert stored() == 48 and AuditEvent.objects.filter(action=ACTION).count() == 1


def test_the_form_saves_through_the_service_and_the_profile_shows_it(client, lab, admin):
    client.force_login(admin)
    page = client.get(reverse("lab-profile")).content.decode()
    assert "Longest time in fixative before grossing" in page and "Not set" in page
    form = client.get(reverse(URL))
    assert form.status_code == 200
    assert 'type="number"' not in form.content.decode()  # no browser spinner
    saved = client.post(
        reverse(URL),
        {
            "fixative_limit_hours": "48",
            "reason": "Synthetic policy.",
            "original_state": token(client),
        },
        follow=True,
    )
    assert saved.redirect_chain[-1][0] == reverse("lab-profile")
    text = saved.content.decode()
    assert "Longest time in fixative set to 48 hours." in text
    assert "48 hours" in text and "Longest time in fixative changed" in text
    assert "Not set, now 48 hours" in text and "Synthetic policy." in text
    assert stored() == 48
    event = AuditEvent.objects.get(action=ACTION)
    assert event.actor == admin and event.reason == "Synthetic policy."

    cleared = client.post(
        reverse(URL),
        {
            "fixative_limit_hours": "",
            "reason": "Synthetic withdrawal.",
            "original_state": token(client),
        },
        follow=True,
    )
    text = cleared.content.decode()
    assert "Longest time in fixative cleared." in text and "48 hours, cleared" in text
    assert stored() is None


def test_a_refused_save_keeps_the_input(client, lab, admin):
    client.force_login(admin)
    stale = token(client)
    save(admin, 48)

    refused = client.post(
        reverse(URL),
        {"fixative_limit_hours": "96", "reason": "Typed reason.", "original_state": stale},
    )
    text = refused.content.decode()
    assert refused.status_code == 200 and "changed after you opened it" in text
    assert 'value="96"' in text and "Typed reason." in text
    assert stored() == 48

    fresh = token(client)
    unchanged = client.post(
        reverse(URL),
        {"fixative_limit_hours": "48", "reason": "Typed again.", "original_state": fresh},
    )
    text = unchanged.content.decode()
    assert unchanged.status_code == 200 and "Change at least one detail before saving." in text
    assert 'value="48"' in text and "Typed again." in text

    for typed in ("0", "721", "1.5", "forty"):
        invalid = client.post(
            reverse(URL),
            {"fixative_limit_hours": typed, "reason": "Typed.", "original_state": fresh},
        )
        assert invalid.status_code == 200
        assert "fixative_limit_hours" in invalid.context["form"].errors, typed
        assert f'value="{typed}"' in invalid.content.decode()
    no_reason = client.post(
        reverse(URL), {"fixative_limit_hours": "72", "reason": " ", "original_state": fresh}
    )
    assert no_reason.status_code == 200 and "reason" in no_reason.context["form"].errors
    missing_token = client.post(reverse(URL), {"fixative_limit_hours": "72", "reason": "Typed."})
    assert missing_token.status_code == 200 and stored() == 48
    assert AuditEvent.objects.filter(action=ACTION).count() == 1


def test_form_responses_are_never_cached(client, lab, admin, staff):
    client.force_login(admin)
    for response in (
        client.get(reverse(URL)),
        client.post(reverse(URL), {"fixative_limit_hours": "0", "reason": "x"}),
    ):
        assert "no-store" in response["Cache-Control"]
    client.force_login(staff("fixative-cache-reader", "histotechnologist"))
    refused = client.get(reverse(URL))
    assert refused.status_code == 403 and "no-store" in refused["Cache-Control"]


def test_without_a_laboratory_the_form_offers_no_change(client, admin):
    client.force_login(admin)
    page = client.get(reverse(URL))
    assert page.status_code == 200 and b"No laboratory configured" in page.content
    posted = client.post(reverse(URL), {"fixative_limit_hours": "48", "reason": "x"})
    assert posted.status_code == 200 and not Lab.objects.exists()


# --- The demonstration's limit is marked wherever it is shown (review R2) ---


def seal(lab, admin):
    """Make this database the sealed demonstration, as seed_demo does (core.demo)."""
    from core import demo
    from core.audit import record_event

    with transaction.atomic():
        record_event(
            actor=admin,
            action=demo.SEAL_ACTION,
            obj=lab,
            after={"seal": demo.seal_for(lab, admin)},
            reason="Demonstration laboratory created by seed_demo",
        )


@pytest.mark.parametrize("sealed", [True, False])
def test_the_limit_is_marked_as_a_demonstration_value_in_the_demonstration(
    client, lab, admin, staff, sealed
):
    save(admin, 24)
    if sealed:
        seal(lab, admin)
    mark = "24 hours (demonstration value)"
    client.force_login(staff("fixative-reader", "pathologists_assistant"))
    profile = client.get(reverse("lab-profile")).content.decode()
    dashboard = client.get(reverse("dashboard")).content.decode()
    queue = client.get(reverse("histology:queue")).content.decode()
    for body in (profile, dashboard, queue):
        assert (mark in body) == sealed
        assert "24 hours" in body


# --- Unapplying core.0004 (review R3) ---


def _reverse_guard():
    from importlib import import_module

    return (
        import_module("core.migrations.0004_lab_fixative_limit")
        .Migration.operations[-1]
        .reverse_sql
    )


def test_unapplying_is_refused_while_a_limit_is_set_or_its_history_exists(lab, admin):
    from django.db import DatabaseError, connection

    save(admin, 24)
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match="Refusing to unapply core.0004"):
            with transaction.atomic():
                cursor.execute(_reverse_guard())
    save(admin, None, reason="Synthetic policy withdrawn.")  # cleared, but its history remains
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match="Refusing to unapply core.0004"):
            with transaction.atomic():
                cursor.execute(_reverse_guard())
    assert AuditEvent.objects.filter(action=ACTION).count() == 2


def test_unapplying_passes_when_no_limit_was_ever_set(lab):
    from django.db import connection

    with connection.cursor() as cursor, transaction.atomic():
        cursor.execute(_reverse_guard())


# --- The service decides only at READ COMMITTED (sibling rule 4) ---


@pytest.mark.django_db(transaction=True)
def test_the_service_refuses_at_a_stricter_isolation(lab, admin):
    from django.db import connection

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            save(admin, 24)
    assert stored() is None and not AuditEvent.objects.filter(action=ACTION).exists()
