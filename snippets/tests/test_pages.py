import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from catalog.models import Procedure
from snippets.models import Scope, Snippet, Target

from .test_editorial import personal, shared

pytestmark = pytest.mark.django_db


def _unselected(field, placeholder):
    options = [option.data for option in field.subwidgets]
    assert (options[0]["value"], options[0]["label"]) == ("", placeholder)
    assert not any(option["value"] and option["selected"] for option in options)
    return {str(option["value"]): option["label"] for option in options}


def test_management_http_scope_and_no_text_in_the_grid(
    client, pathologist, supervisor, portal_user, make_user
):
    personal_snippet = personal(pathologist, "MY-CODE")
    shared_snippet = shared(supervisor, "SHARED-CODE")
    second = make_user("snippet-combined", "pathologist", "supervisor")
    other = personal(second, "OTHER-CODE")
    list_url = reverse("snippets:list")
    private_url = reverse("snippets:detail", args=[personal_snippet.pk])
    assert client.get(list_url).status_code == 302
    client.force_login(portal_user)
    assert client.get(list_url).status_code == 403

    client.force_login(second)
    response = client.get(list_url)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert b"SHARED-CODE" in response.content and b"OTHER-CODE" in response.content
    assert b"MY-CODE" not in response.content and b"Shared example." not in response.content
    assert client.get(private_url).status_code == 404
    assert (
        client.post(
            reverse("snippets:edit", args=[personal_snippet.pk]),
            {"text": "Spoofed", "reason": "Test", "expected_revision": 1},
        ).status_code
        == 404
    )
    second.groups.remove(Group.objects.get(name="pathologist"))
    assert client.get(reverse("snippets:detail", args=[other.pk])).status_code == 404

    client.force_login(pathologist)
    response = client.get(private_url)
    assert response.status_code == 200 and b"Personal example." in response.content
    assert client.get(reverse("snippets:detail", args=[shared_snippet.pk])).status_code == 404


def test_operator_can_create_edit_and_retire_with_fallback_and_errors(client, pathologist):
    client.force_login(pathologist)
    create_url = reverse("snippets:create")
    initial = {
        "scope": Scope.PERSONAL,
        "target": Target.DIAGNOSIS,
        "code": "quick-note",
        "text": "Example wording.",
    }
    assert client.get(create_url).status_code == 200
    response = client.post(create_url, {**initial, "code": "ＦＯＯ"})
    assert response.status_code == 200 and b"1 to 24 characters" in response.content
    assert client.post(create_url, {**initial, "scope": Scope.SHARED}).status_code == 200
    assert not Snippet.objects.exists()
    response = client.post(create_url, initial)
    snippet = Snippet.objects.get()
    detail_url = reverse("snippets:detail", args=[snippet.pk])
    assert response.status_code == 302 and response.url == detail_url
    assert b"/QUICK-NOTE" in client.get(detail_url).content
    response = client.post(create_url, initial)
    assert response.status_code == 200 and b"This code is already used" in response.content

    edit_url = reverse("snippets:edit", args=[snippet.pk])
    response = client.post(
        edit_url, {"text": "Changed wording.", "reason": "Clarify.", "expected_revision": 1}
    )
    assert response.status_code == 302 and response.url == detail_url
    response = client.post(
        edit_url, {"text": "My stale typing.", "reason": "Clarify.", "expected_revision": 1}
    )
    assert response.status_code == 200
    assert b"This snippet changed" in response.content and b"My stale typing." in response.content

    retire_url = reverse("snippets:retire", args=[snippet.pk])
    response = client.post(retire_url, {"reason": "Out of use.", "expected_revision": 2})
    assert response.status_code == 302 and response.url == detail_url
    response = client.get(detail_url)
    assert b"Snippet retired" in response.content and b"Out of use." in response.content
    assert b"Changed wording." in response.content and b"Example wording." in response.content
    assert b"Edit snippet</a>" not in response.content
    response = client.get(reverse("snippets:list"), {"status": "invalid"})
    assert response.status_code == 200
    assert b"These filters cannot be applied" in response.content
    assert b"/QUICK-NOTE" not in response.content


@pytest.mark.parametrize("retain_shared_access", [True, False])
def test_scope_lost_after_validation_cannot_fall_back_on_retry(
    client, pathologist, monkeypatch, retain_shared_access
):
    from snippets import views

    if retain_shared_access:
        pathologist.groups.add(Group.objects.get_or_create(name="supervisor")[0])
    client.force_login(pathologist)
    url = reverse("snippets:create")
    assert client.get(url).status_code == 200
    real_create = views.create_snippet

    def remove_personal_role(actor, **details):
        pathologist.groups.remove(Group.objects.get(name="pathologist"))
        return real_create(actor, **details)

    monkeypatch.setattr(views, "create_snippet", remove_personal_role)
    data = {
        "scope": Scope.PERSONAL,
        "target": Target.COMMENT,
        "code": "REVIEW",
        "text": "Personal wording awaiting review.",
    }
    response = client.post(url, data)
    if not retain_shared_access:
        assert response.status_code == 403 and b"awaiting review" not in response.content
    else:
        assert response.status_code == 200
        assert b"That scope is unavailable" in response.content
        assert b"Personal wording awaiting review." in response.content
        assert _unselected(response.context["form"]["scope"], "Choose a scope") == {
            "": "Choose a scope",
            Scope.SHARED: "Shared",
        }
        assert client.post(url, {**data, "scope": ""}).status_code == 200
    assert not Snippet.objects.filter(code="REVIEW").exists()


@pytest.mark.parametrize("stage", ["before_submission", "during_write"])
def test_gross_procedure_retry_requires_an_explicit_choice(client, supervisor, monkeypatch, stage):
    from snippets import views

    client.force_login(supervisor)
    procedure = Procedure.objects.create(code="LOCAL-EX", name="Invented procedure")
    url = reverse("snippets:create")
    assert client.get(url).status_code == 200
    real_create = views.create_snippet

    def retire_procedure():
        Procedure.objects.filter(pk=procedure.pk).update(is_active=False)

    def change_procedure(actor, **details):
        retire_procedure()
        return real_create(actor, **details)

    if stage == "before_submission":
        retire_procedure()
    else:
        monkeypatch.setattr(views, "create_snippet", change_procedure)
    data = {
        "scope": Scope.SHARED,
        "target": Target.GROSS,
        "procedure": str(procedure.pk),
        "code": "REVIEW",
        "text": "Wording for review.",
    }
    response = client.post(url, data)
    assert response.status_code == 200
    assert response.context["form"].errors["procedure"]
    assert b"Wording for review." in response.content
    choices = _unselected(response.context["form"]["procedure"], "Choose a procedure")
    assert choices["any"] == "Any procedure"
    assert str(procedure.pk) not in choices
    assert client.post(url, {**data, "procedure": ""}).status_code == 200
    assert not Snippet.objects.filter(code="REVIEW").exists()
    assert client.post(url, {**data, "procedure": "any"}).status_code == 302
    assert Snippet.objects.get(code="REVIEW").procedure_id is None

    active = Procedure.objects.create(code="OTHER-EX", name="Another invented procedure")
    response = client.post(url, {**data, "procedure": str(active.pk), "code": "NAMED"})
    assert response.status_code == 302
    assert Snippet.objects.get(code="NAMED").procedure_id == active.pk


@pytest.mark.parametrize("target", [None, "", "unavailable"])
def test_missing_or_invalid_narrative_field_stays_unselected(client, supervisor, target):
    client.force_login(supervisor)
    url = reverse("snippets:create")
    data = {"scope": Scope.SHARED, "code": "REVIEW", "text": "Wording for review."}
    if target is not None:
        data["target"] = target
    response = client.post(url, data)
    assert response.status_code == 200
    assert response.context["form"].errors["target"]
    _unselected(response.context["form"]["target"], "Choose a narrative field")
    assert b"Wording for review." in response.content
    assert not Snippet.objects.filter(code="REVIEW").exists()
