"""D15 (round-two verification): the case's draft history places a replacement after the removal
that freed its part, whatever the clock read. Adopted from the reviewer's
test_review_diagnosis_verify_return.py; the service now reads the database's clock, so the one
controlled reading is pinned through signout.diagnosis._database_clock instead of timezone.now.
Synthetic data only."""

import pytest
from django.urls import reverse
from django.utils import timezone

from signout import diagnosis
from signout.selectors import draft_history
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic case fixtures
from signout.tests.diagnosis_helpers import draft, remove

pytestmark = pytest.mark.django_db(transaction=True)


def test_history_places_a_replacement_after_the_removal_that_freed_its_part(
    client, pathologist, supervisor, mine, ids, monkeypatch
):
    instant = timezone.now()
    monkeypatch.setattr(diagnosis, "_database_clock", lambda: instant)
    first = draft(pathologist, mine, ids[:1], "First synthetic wording.")
    remove(pathologist, first)
    replacement = draft(pathologist, mine, ids[:1], "Replacement synthetic wording.")
    expected = [(first.pk, 1), (first.pk, 2), (replacement.pk, 1)]
    client.force_login(supervisor)
    response = client.get(reverse("signout:case", args=[mine.pk]))
    assert response.status_code == 200
    assert not first.links.filter(released_at=None).exists()
    assert replacement.links.filter(released_at=None).count() == 1
    history = [(row.diagnosis_pk, row.number) for row in draft_history(supervisor, mine.pk)]
    assert [(row.diagnosis_pk, row.number) for row in response.context["draft_history"]] == history
    assert history == expected, (
        "The case history places the new draft before the preceding removal."
    )
