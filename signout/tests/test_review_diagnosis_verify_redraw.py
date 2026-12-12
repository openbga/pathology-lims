"""D07 (diagnosis review, fix verification): a refused form redrawn after a change between the
attempt and the redraw describes only the redraw's reading. Copied from the reviewer's module.
Synthetic data only."""

import pytest
from django.test.html import parse_html
from django.urls import reverse

from signout import diagnosis_views
from signout.tests.conftest import *  # noqa: F403 - synthetic staff and case fixtures
from signout.tests.diagnosis_helpers import *  # noqa: F403 - assigned case and its parts
from signout.tests.diagnosis_helpers import change, draft, post_diagnosis, remove
from signout.tests.test_review_diagnosis_round1_interface import content, descendants

pytestmark = pytest.mark.django_db(transaction=True)


def edit_url(saved):
    return reverse("signout:diagnosis-edit", args=[saved.case_id, saved.pk])


def draft_form(response):
    assert response.status_code == 200
    page = parse_html(response.content.decode())
    return next(
        node
        for node in descendants(page, "form")
        if any(
            dict(field.attributes).get("name") == "revision" for field in descendants(node, "input")
        )
    )


def checked_parts(form):
    boxes = [dict(node.attributes) for node in descendants(form, "input")]
    return {int(box["value"]) for box in boxes if box.get("name") == "parts" and "checked" in box}


def save_available(form):
    return any(
        content(button).strip() == "Save the diagnosis" for button in descendants(form, "button")
    )


def just_before_redraw(monkeypatch, update):
    """Place one ordinary committed change between validation and the next page reading."""
    redraw = diagnosis_views._redraw

    def after_update(*args, **kwargs):
        update()
        return redraw(*args, **kwargs)

    monkeypatch.setattr(diagnosis_views, "_redraw", after_update)


def test_redraw_of_a_blank_field_accepts_a_checked_part_that_has_become_available(
    client, pathologist, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids[:1], "Draft for A.")
    client.force_login(pathologist)
    url = edit_url(saved)
    opened = client.get(url)
    claim = opened.context["form"]["revision"].value()
    other = draft(pathologist, mine, ids[1:], "Temporary draft for B.")
    just_before_redraw(monkeypatch, lambda: remove(pathologist, other))
    response = post_diagnosis(client, url, {"revision": claim, "parts": ids, "text": ""})
    form = draft_form(response)
    assert checked_parts(form) == set(ids)
    assert "text" in response.context["form"].errors
    assert set(response.context["form"].errors) == {"text"}, (
        "The page flags a checked part that its current reading offers again.",
        response.context["form"].errors.as_text(),
    )


def test_stale_comparison_after_an_unchanged_submission_reports_the_new_difference(
    client, pathologist, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids[:1], "Initial wording.")
    client.force_login(pathologist)
    url = edit_url(saved)
    opened = client.get(url).context["form"]
    posted = {
        name: opened[name].value()
        for name in ("revision", "parts", "text", "microscopic", "comment")
    }
    just_before_redraw(monkeypatch, lambda: change(pathologist, saved, ids, "Expanded wording."))
    response = post_diagnosis(client, url, posted)
    assert save_available(draft_form(response))
    changed = response.context["saved_now"]
    form = response.context["form"]
    assert changed.revision == int(form["revision"].value()) == 2
    assert changed.text == "Expanded wording." and form["text"].value() == "Initial wording."
    errors = " ".join(form.non_field_errors())
    assert "revision 2" in errors
    assert "parts and texts are as saved" not in errors, errors
