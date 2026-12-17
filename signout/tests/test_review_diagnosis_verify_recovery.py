"""Review (round 2, D06): when every part is covered again, a draft removed meanwhile offers only
the recovery the writer can take (copy the text), never "save it as a new diagnosis". Adopted from
the reviewer's test_review_diagnosis_verify_neighbours.py. Synthetic data only."""

import pytest
from django.urls import reverse

from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic case and part fixtures
from signout.tests.diagnosis_helpers import draft, post_diagnosis, remove


@pytest.mark.django_db
def test_removed_and_fully_recovered_parts_offer_only_an_action_the_writer_can_take(
    mine, pathologist, client, ids
):
    old = draft(pathologist, mine, ids, "Original.")
    url = reverse("signout:diagnosis-edit", args=[mine.pk, old.pk])
    client.force_login(pathologist)
    assert client.get(url).status_code == 200
    remove(pathologist, old)
    replacement = draft(pathologist, mine, ids, "Replaced in a second page.")
    answered = post_diagnosis(client, url, {"revision": 1, "text": "Still typing.", "parts": ids})
    assert answered.status_code == 200
    assert answered.context["no_submit"] and answered.context["no_choice"]
    assert answered.context["form"]["text"].value() == "Still typing."
    assert old.revisions.count() == 2 and replacement.revisions.count() == 1
    explanation = " ".join(map(str, answered.context["form"].non_field_errors())).lower()
    assert "removed" in explanation
    assert "save it as a new diagnosis" not in explanation, explanation


@pytest.mark.django_db
def test_remove_has_its_own_confirmation_page_without_javascript(mine, pathologist, client, ids):
    """D17: the case page's Remove is a link to a confirmation page (the dialog opens over it with
    JavaScript); the page names the parts, carries the revision shown and removes nothing itself."""
    saved = draft(pathologist, mine, ids[:1], "For confirmation.")
    client.force_login(pathologist)
    url = reverse("signout:diagnosis-remove", args=[mine.pk, saved.pk])
    case_page = client.get(reverse("signout:case", args=[mine.pk])).content.decode()
    assert f'href="{url}"' in case_page
    page = client.get(url)
    assert page.status_code == 200
    body = page.content.decode()
    assert "Remove the diagnosis of part A?" in body
    assert 'name="revision" value="1"' in body and f'action="{url}"' in body
    saved.refresh_from_db()
    assert saved.removed_at is None
    assert client.post(url, {"revision": 1}).status_code == 302
    saved.refresh_from_db()
    assert saved.removed_at is not None


@pytest.mark.django_db
def test_the_confirmation_page_is_refused_to_one_who_may_not_draft(mine, pathologist, client, ids):
    from django.contrib.auth import get_user_model

    saved = draft(pathologist, mine, ids[:1], "For confirmation.")
    other = get_user_model().objects.create_user("histo-remove", "h@example.invalid", "x-Pw-9381!")
    from django.contrib.auth.models import Group

    other.groups.add(Group.objects.get_or_create(name="histotechnologist")[0])
    client.force_login(other)
    url = reverse("signout:diagnosis-remove", args=[mine.pk, saved.pk])
    assert client.get(url).status_code == 403
