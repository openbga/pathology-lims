"""Evidence from ordinary review, start and name-reveal pages on synthetic records."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.models import Case
from core.patient_information import fields_of
from emergency import services
from emergency.tests.conftest import name_reveal, shown
from patients.models import Patient


@pytest.mark.parametrize("route", ["emergency:list", "emergency:use"])
def test_review_pages_read_only_case_reference_fields(
    route, client, a_case, reviewer, make_use, user_with_emergency
):
    use = make_use(user_with_emergency, a_case, over=True)
    client.force_login(reviewer)
    url = reverse(route, args=[use.pk] if route == "emergency:use" else [])
    with CaptureQueriesContext(connection) as capture:
        response = client.get(url)
    assert response.status_code == 200 and use.number in response.content.decode()
    forbidden = {f'"cases_case"."{field}"' for field in fields_of(Case)}
    fetched = {column for column in forbidden if any(column in q["sql"] for q in capture)}
    assert fetched == set()


def test_case_name_reveal_loads_only_needed_identifying_fields(
    client, a_case, make_use, user_with_emergency
):
    make_use(user_with_emergency, a_case)
    client.force_login(user_with_emergency)
    url = name_reveal(a_case)
    with CaptureQueriesContext(connection) as capture:
        response = client.post(url)
    assert response.status_code == 200
    # Compare whole columns in the projection. A calculated calendar-year range
    # may legitimately reference the birth year in its database expression.
    projected = set()
    for query in capture:
        sql = query["sql"]
        if sql.startswith('SELECT "patients_patient"."id",'):
            projected.update(sql.partition(" FROM ")[0].removeprefix("SELECT ").split(", "))
    extra = fields_of(Patient) - {"given_names", "family_name"}
    assert {field for field in extra if f'"patients_patient"."{field}"' in projected} == set()


@pytest.mark.parametrize("ending", ["capability", "role", "account", "last-day"])
def test_reviewer_can_review_once_the_documented_use_has_ended(
    ending, client, user_with_emergency, reviewer, a_case, make_use
):
    from emergency.tests.test_services import _deactivate, _lapse, _remove_direct, _remove_role

    use = make_use(user_with_emergency, a_case)
    stop = {
        "capability": _remove_direct,
        "role": _remove_role,
        "account": _deactivate,
        "last-day": _lapse,
    }
    stop[ending](user_with_emergency)
    client.force_login(reviewer)
    response = client.get(reverse("emergency:use", args=[use.pk]))
    assert response.status_code == 200
    assert response.context["form"] is not None, response.context["status"]


def test_losing_a_simultaneous_review_keeps_the_reviewers_own_words(
    client, reviewer, make_user, user_with_emergency, a_case, make_use
):
    use = make_use(user_with_emergency, a_case, over=True)
    client.force_login(reviewer)
    url = reverse("emergency:use", args=[use.pk])
    form = client.get(url).context["form"]
    assert form is not None
    issued = form.initial["shown"]
    other = make_user("other-reviewer", "admin")
    services.record_review(
        actor=other,
        use_id=use.pk,
        outcome="appropriate",
        note="The first reviewer checked the procedure.",
        shown=shown(use, other),
    )
    own_note = "The second reviewer also checked the call register."
    response = client.post(url, {"outcome": "appropriate", "note": own_note, "shown": issued})
    assert response.status_code == 200
    assert services.ALREADY_REVIEWED.split(".")[0] in response.content.decode()
    assert "The first reviewer checked the procedure." in response.content.decode()
    assert own_note in response.content.decode()


def test_disabling_starts_while_a_form_is_open_keeps_the_explanation(
    client, reviewer, user_with_emergency, a_case, lab_settings
):
    client.force_login(user_with_emergency)
    url = reverse("emergency:start", args=[a_case.pk])
    assert client.get(url).context["form"] is not None
    services.save_settings(
        actor=reviewer,
        minutes=None,
        reasons=lab_settings.reasons,
        notify_roles=["admin"],
        expected_revision=lab_settings.revision,
        reason="Suspend new starts during the exercise.",
    )
    words = "The synthetic exercise requires a prompt answer."
    response = client.post(
        url,
        {
            "settings_revision": lab_settings.revision,
            "reason": lab_settings.reasons[0],
            "explanation": words,
        },
    )
    assert response.status_code == 200
    assert words in response.content.decode()
