import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from snippets.models import Scope, Snippet, Target

from .test_editorial import personal, shared

pytestmark = pytest.mark.django_db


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
