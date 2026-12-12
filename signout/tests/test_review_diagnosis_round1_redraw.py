"""Independent comparisons between an authorized pathologist's open and saved drafts."""

import pytest
from django.core.exceptions import ValidationError
from django.test.html import parse_html
from django.urls import reverse

from signout import diagnosis_views
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic case and part fixtures
from signout.tests.diagnosis_helpers import change, draft, post_diagnosis

pytestmark = pytest.mark.django_db


def status_notice(response):
    def elements(node):
        for child in node.children:
            if not isinstance(child, str):
                yield child
                yield from elements(child)

    return next(
        node
        for node in elements(parse_html(response.content.decode()))
        if dict(node.attributes).get("role") == "status" and "Saved meanwhile" in str(node)
    )


def test_stale_message_and_redrawn_claim_describe_one_saved_revision(
    client, pathologist, mine, ids, monkeypatch
):
    original = draft(pathologist, mine, ids, "Original.")
    client.force_login(pathologist)
    url = reverse("signout:diagnosis-edit", args=[mine.pk, original.pk])
    opened = client.get(url).context["form"]["revision"].value()
    second = change(pathologist, original, ids, "Second wording.")
    check = diagnosis_views.save_diagnosis

    def submit(**kwargs):
        try:
            return check(**kwargs)
        except ValidationError:
            # A second browser saves after the first refusal and before its page is redrawn.
            change(pathologist, second, ids, "Third wording.")
            raise

    monkeypatch.setattr(diagnosis_views, "save_diagnosis", submit)
    response = post_diagnosis(
        client, url, {"revision": opened, "parts": ids, "text": "Still typing."}
    )
    assert response.status_code == 200
    original.refresh_from_db()
    form = response.context["form"]
    assert original.revision == int(form["revision"].value()) == 3
    assert original.text == "Third wording." and form["text"].value() == "Still typing."
    assert "revision 3" in str(status_notice(response))
    errors = form.non_field_errors().as_text()
    assert "revision 2" not in errors, f"Redrawn page refers to a superseded revision: {errors}"


def test_saved_comparison_distinguishes_microscopy_from_comment(client, pathologist, mine, ids):
    original = draft(pathologist, mine, ids, "Original.")
    client.force_login(pathologist)
    url = reverse("signout:diagnosis-edit", args=[mine.pk, original.pk])
    words = "Observation for comparison."
    changed = change(pathologist, original, ids, "Second.", microscopic=words)
    posted = {"revision": 1, "parts": ids, "text": "Still typing."}
    microscopic = str(status_notice(post_diagnosis(client, url, posted))).lower()
    change(pathologist, changed, ids, "Second.", comment=words)
    comment = str(status_notice(post_diagnosis(client, url, posted))).lower()
    assert words.lower() in microscopic and words.lower() in comment
    assert "microscopic description" in microscopic and "comment" in comment, (
        "The saved comparison shows the same words without identifying their field."
    )
