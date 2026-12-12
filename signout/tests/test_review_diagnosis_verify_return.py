"""D07 (diagnosis review, fix verification): a refusal followed by a second ordinary account or
assignment change before the redraw. Copied from the reviewer's module. Synthetic data only."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from signout import diagnosis_views
from signout.diagnosis import NOT_ALLOWED
from signout.selectors import pathologist_label
from signout.services import assign_case
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic case fixtures
from signout.tests.diagnosis_helpers import draft, post_diagnosis

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("transition", ["handover_back", "role_restored"])
def test_redraw_after_a_temporary_refusal_describes_the_current_writer(
    transition, client, pathologist, pathologist_two, supervisor, mine, ids, monkeypatch
):
    saved = draft(pathologist, mine, ids, "Initially saved.")
    client.force_login(pathologist)
    url = reverse("signout:diagnosis-edit", args=[mine.pk, saved.pk])
    assert client.get(url).status_code == 200
    try_save = diagnosis_views.save_diagnosis
    group = Group.objects.get(name="pathologist")

    def handover(to):
        current = mine.assignments.get(replaced_by__isnull=True)
        assign_case(
            actor=supervisor,
            case_id=mine.pk,
            pathologist=to,
            seen=current.pk,
            reason="Scheduled coverage change.",
        )

    def during_submit(**values):
        if transition == "handover_back":
            handover(pathologist_two)
        else:
            pathologist.groups.remove(group)
        try:
            return try_save(**values)
        finally:
            if transition == "handover_back":
                handover(pathologist)
            else:
                pathologist.groups.add(group)

    monkeypatch.setattr(diagnosis_views, "save_diagnosis", during_submit)
    response = post_diagnosis(
        client, url, {"revision": 1, "parts": ids, "text": "New synthetic text."}
    )
    assert response.status_code == 200
    saved.refresh_from_db()
    assert saved.revision == 1 and saved.text == "Initially saved."
    assert mine.assignments.get(replaced_by__isnull=True).pathologist_id == pathologist.pk
    assert pathologist.groups.filter(pk=group.pk).exists()
    form = response.context["form"]
    assert not response.context["no_submit"] and form["text"].value() == "New synthetic text."
    errors = " ".join(form.non_field_errors())
    assert errors
    assert f"This case is assigned to {pathologist_label(pathologist_two)}" not in errors, errors
    assert NOT_ALLOWED not in errors, errors
