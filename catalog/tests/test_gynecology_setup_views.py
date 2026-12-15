"""Staff setup pages for gynecologic choices and explicit personal release authority."""

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog import gynecology
from catalog.models import GynecologyAuthority, GynecologyChoice
from catalog.services import CHANGED

from .conftest import KEEPERS, READ_ONLY

pytestmark = pytest.mark.django_db


def choice_url(action, pk=None):
    return reverse(f"catalog:gynecology-choice-{action}", args=[pk] if pk is not None else [])


def authority_url(action, pk=None):
    return reverse(f"catalog:gynecology-authority-{action}", args=[pk] if pk is not None else [])


@pytest.fixture
def subject(make_user):
    return make_user("example-tech", "cytotechnologist", first_name="Example", last_name="Screener")


@pytest.fixture
def choice(keeper):
    return gynecology.create_choice(
        actor=keeper, kind="interpretation", code="DEMO", wording="Example wording"
    )


def test_empty_setup_and_eligibility(client, keeper, subject, make_user):
    client.force_login(keeper)
    choices = client.get(choice_url("list"))
    assert b"No gynecologic choices yet" in choices.content
    assert authority_url("list").encode() in choices.content
    assert (
        b"No eligible cytotechnologists or saved decisions"
        not in client.get(authority_url("list")).content
    )
    assert not GynecologyAuthority.objects.exists()
    assert b"of <strong>1</strong> person" in client.get(authority_url("list")).content
    subject.is_active = False
    subject.save(update_fields=["is_active"])
    make_user("example-admin", "admin")
    authority = client.get(authority_url("list"))
    assert b"No eligible cytotechnologists or saved decisions" in authority.content
    assert b"Example Screener" not in authority.content
    assert client.get(authority_url("grant", subject.pk)).status_code == 404
    response = client.post(
        authority_url("grant", subject.pk), {"expected_revision": 0, "reason": "Example decision"}
    )
    assert b"This person is no longer available for this action." in response.content
    assert b"Example decision" in response.content
    assert b"Example Screener" not in response.content
    assert not GynecologyAuthority.objects.exists()


@pytest.mark.parametrize("role", KEEPERS + READ_ONLY)
def test_staff_read_choices_but_only_keepers_read_settings_and_mutate(
    client, make_user, choice, subject, role
):
    keeper = role in KEEPERS
    client.force_login(make_user(f"example-{role}", role))
    for path in (choice_url("list"), choice_url("detail", choice.pk)):
        response = client.get(path)
        assert response.status_code == 200
        assert b"Example wording" in response.content
        assert b"Example Screener" not in response.content
    assert (authority_url("list").encode() in client.get(choice_url("list")).content) == keeper
    detail = client.get(choice_url("detail", choice.pk)).content
    assert b"High-grade or malignant" in detail
    history_link = choice_url("history", choice.pk).encode()
    assert (history_link in detail) == keeper
    for path in (
        choice_url("history", choice.pk),
        choice_url("create"),
        choice_url("edit", choice.pk),
        authority_url("list"),
        authority_url("detail", subject.pk),
        authority_url("grant", subject.pk),
    ):
        assert client.get(path).status_code == (200 if keeper else 403), path
    if not keeper:
        for path in (
            choice_url("create"),
            choice_url("edit", choice.pk),
            authority_url("grant", subject.pk),
            authority_url("withdraw", subject.pk),
        ):
            assert client.post(path).status_code == 403


def test_portal_cannot_read_or_change_settings(client, portal_user, choice, subject):
    portal_user.groups.add(Group.objects.get(name="supervisor"))
    client.force_login(portal_user)
    for path in (
        choice_url("list"),
        choice_url("detail", choice.pk),
        choice_url("history", choice.pk),
        authority_url("list"),
        authority_url("detail", subject.pk),
    ):
        assert client.get(path).status_code == 403, path
    for path in (
        choice_url("create"),
        choice_url("edit", choice.pk),
        authority_url("grant", subject.pk),
        authority_url("withdraw", subject.pk),
    ):
        assert client.get(path).status_code == client.post(path).status_code == 403, path


def test_choice_validation_kind_status_filters_and_immutable_revisions(client, keeper):
    client.force_login(keeper)
    new = choice_url("create")
    data = {"code": "demo-a", "wording": "Example wording A", "position": "4"}
    response = client.post(new, {"kind": "adequacy", **data, "allow_release": "on"})
    assert b"Only an interpretation can allow release." in response.content
    response = client.post(new, {"kind": "adequacy", **data, "requires_correlation": "on"})
    assert b"Only an interpretation can be marked high-grade or malignant." in response.content
    assert not GynecologyChoice.objects.exists()
    assert client.post(new, {"kind": "adequacy", **data}).status_code == 302
    adequacy = GynecologyChoice.objects.get()
    assert adequacy.code == "DEMO-A"
    form = client.get(choice_url("edit", adequacy.pk)).context["form"]
    assert {"kind", "code", "is_negative", "allow_release"}.isdisjoint(form.fields)
    assert "requires_correlation" not in form.fields
    response = client.post(new, {"kind": "interpretation", **data, "allow_release": "on"})
    assert b"Mark the interpretation Negative to allow release." in response.content
    data["wording"] = "Example wording B"
    assert (
        client.post(
            new, {"kind": "interpretation", **data, "is_negative": "on", "allow_release": "on"}
        ).status_code
        == 302
    )
    choice = GynecologyChoice.objects.get(kind="interpretation")
    assert choice.is_negative and choice.allow_release
    response = client.get(choice_url("list"), {"kind": "adequacy"})
    assert list(response.context["page_obj"]) == [adequacy]
    assert (
        b"of <strong>1</strong> choice" in response.content
        and b"of <strong>1</strong> choices" not in response.content
    )
    edit_path = choice_url("edit", choice.pk)
    page = client.get(edit_path)
    revision = page.context["form"]["expected_revision"].value()
    assert b"data-vr-kept" not in page.content
    edit = {
        "wording": "Revised example B",
        "position": "8",
        "is_negative": "on",
        "reason": "Example choice retirement",
        "expected_revision": revision,
    }
    assert (
        client.post(edit_path, {**edit, "kind": "adequacy", "code": "CHANGED"}).status_code == 302
    )
    choice.refresh_from_db()
    assert (choice.kind, choice.code, choice.is_active) == ("interpretation", "DEMO-A", False)
    assert not gynecology.offered("interpretation").exists()
    assert list(client.get(choice_url("list"), {"active": "no"}).context["page_obj"]) == [choice]
    stale = client.post(edit_path, {**edit, "wording": "Stale example wording"})
    assert CHANGED[GynecologyChoice].encode() in stale.content
    assert b"Stale example wording" in stale.content
    assert stale.context["form"]["expected_revision"].value() == "1"
    history = client.get(choice_url("history", choice.pk)).content
    assert history.index(b"Example wording B \xc2\xb7 Active") < history.index(
        b"Revised example B \xc2\xb7 Retired"
    )
    assert b"Example choice retirement" in history
    assert choice.revisions.count() == 2


def test_stale_edit_cannot_clear_the_saved_classification(client, keeper, choice):
    client.force_login(keeper)
    path = choice_url("edit", choice.pk)
    data = {
        "wording": choice.wording,
        "position": "0",
        "is_active": "on",
        "reason": "Example classification change",
        "expected_revision": "1",
    }
    assert client.post(path, {**data, "requires_correlation": "on"}).status_code == 302
    stale = client.post(path, {**data, "position": "4"})
    assert CHANGED[GynecologyChoice].encode() in stale.content
    assert stale.context["form"]["position"].value() == "4"
    choice.refresh_from_db()
    assert choice.requires_correlation and choice.revisions.count() == 2
    history = client.get(choice_url("history", choice.pk)).content
    assert history.index(b"High-grade or malignant no") < history.index(
        b"High-grade or malignant yes"
    )


def test_explicit_grant_stale_action_role_loss_and_withdrawal(client, keeper, subject, reader):
    client.force_login(keeper)
    subject_url = authority_url("detail", subject.pk)
    grant = authority_url("grant", subject.pk)
    withdraw = authority_url("withdraw", subject.pk)
    assert b"No decision" in client.get(subject_url).content
    grant_page = client.get(grant)
    assert b"data-vr-kept" not in grant_page.content
    assert grant_page.context["form"]["expected_revision"].value() == 0
    assert client.post(grant, {"expected_revision": 0}).context["form"].has_error("reason")
    assert (
        client.post(
            grant, {"expected_revision": 0, "reason": "Example reason for grant"}
        ).status_code
        == 302
    )
    first = gynecology.authority_for(subject.pk)
    assert first.granted and first.sequence == 1
    assert first.created_by == keeper and first.audit_event.reason == "Example reason for grant"
    response = client.post(grant, {"expected_revision": 0, "reason": "Stale grant reason"})
    assert b"The decision changed." in response.content
    assert b"Stale grant reason" in response.content

    subject.groups.clear()
    subject.is_active = False
    subject.save(update_fields=["is_active"])
    response = client.get(subject_url)
    assert b"Ineligible for release" in response.content
    assert withdraw.encode() in response.content
    assert b"Granted" in client.get(authority_url("list")).content
    assert (
        client.post(
            withdraw, {"expected_revision": 1, "reason": "Example reason for withdrawal"}
        ).status_code
        == 302
    )
    latest = gynecology.authority_for(subject.pk)
    assert latest.sequence == 2 and latest.previous == first and not latest.granted
    response = client.post(withdraw, {"expected_revision": 1, "reason": "Stale withdrawal"})
    assert b"The decision changed." in response.content
    response = client.post(grant, {"expected_revision": 2, "reason": "Ineligible grant"})
    assert b"Choose an active cytotechnologist." in response.content
    assert GynecologyAuthority.objects.count() == 2
    history = client.get(subject_url).content
    assert history.index(b"Example reason for grant") < history.index(
        b"Example reason for withdrawal"
    )

    client.force_login(reader)
    response = client.get(subject_url)
    assert response.status_code == 403
    assert b"Example Screener" not in response.content
    assert b"Example reason for grant" not in response.content


def test_keeper_role_rechecked_after_forms_are_opened(client, keeper, subject, choice):
    client.force_login(keeper)
    grant = authority_url("grant", subject.pk)
    edit = choice_url("edit", choice.pk)
    assert client.get(grant).status_code == client.get(edit).status_code == 200
    keeper.groups.set([Group.objects.get(name="cytotechnologist")])
    assert (
        client.post(grant, {"expected_revision": 0, "reason": "Example stale role"}).status_code
        == 403
    )
    assert (
        client.post(edit, {"expected_revision": 1, "reason": "Example stale role"}).status_code
        == 403
    )
    assert client.get(authority_url("list")).status_code == 403
    assert not GynecologyAuthority.objects.exists()
    assert choice.revisions.count() == 1


@pytest.mark.parametrize("setup", ["choice", "authority"])
def test_list_query_budget_does_not_grow_with_page_size(client, keeper, setup):
    client.force_login(keeper)
    if setup == "choice":
        for index in range(30):
            gynecology.create_choice(
                actor=keeper, kind="adequacy", code=f"TEST{index}", wording=f"Example row {index}"
            )
        path = choice_url("list")
    else:
        from accounts.models import User

        people = User.objects.bulk_create(
            [
                User(username=f"example-{index}", email=f"example-{index}@example.invalid")
                for index in range(30)
            ]
        )
        direct_role, _ = Group.objects.get_or_create(name="cytotechnologist")
        User.groups.through.objects.bulk_create(
            [User.groups.through(user=person, group=direct_role) for person in people]
        )
        path = authority_url("list")
    with CaptureQueriesContext(connection) as small:
        first = client.get(path, {"per_page": "25"})
    with CaptureQueriesContext(connection) as large:
        second = client.get(path, {"per_page": "50"})
    assert len(first.context["page_obj"]) == 25
    assert len(second.context["page_obj"]) == 30
    assert len(large) <= len(small) + 1, (len(small), len(large))
    assert len(large) <= 25
