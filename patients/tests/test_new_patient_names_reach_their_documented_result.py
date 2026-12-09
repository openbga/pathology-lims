"""The names round 3 added to the patients surface, each reaching its documented result, and
refused where it should be: the behavioral adapters the boundary gate
(test_patient_interfaces_give_only_authorized_facts.py) asks for when it classifies a new public
function, binding or helper. Synthetic data only."""

from dataclasses import fields
from datetime import date

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from patients import ages, history, selectors, services

from .support import IDENTIFIER, MARKED_TEXT, record_patient
from .test_patient_data_carriers_are_detected import carrier_issues

pytestmark = pytest.mark.django_db


def safe(value, path):
    errors = carrier_issues(value, markers=MARKED_TEXT, path=path)
    assert not errors, "; ".join(errors)


@pytest.fixture
def sample(keeper, female, mrn):
    return record_patient(keeper, female, [(mrn, "Example source", IDENTIFIER)])


@pytest.mark.parametrize("who", ["billing", "portal", "keeper_without_grant", "keeper"])
def test_hold_case_patient_gives_a_keeper_the_case_facts_and_refuses_others(request, who, sample):
    from django.db import transaction

    actor = request.getfixturevalue(who)
    with transaction.atomic():
        if who in {"billing", "portal"}:
            with pytest.raises(PermissionDenied) as refusal:
                services.hold_case_patient(
                    actor=actor, patient_id=sample.pk, collected_on=date(2025, 3, 14)
                )
            safe(refusal.value, "refusal")
            return
        held = services.hold_case_patient(
            actor=actor, patient_id=sample.pk, collected_on=date(2025, 3, 14)
        )
    assert isinstance(held, selectors.CasePatient)
    assert {field.name for field in fields(held)} == {
        "pk",
        "number",
        "revision",
        "sex_id",
        "sex",
        "age_estimated",
        "age_range_upper_years",
    }
    safe(held, "case patient")


@pytest.mark.parametrize("who", ["billing", "portal", "keeper_without_grant"])
def test_hold_identifier_holders_returns_nothing_and_refuses_others(request, who, sample, mrn):
    from django.db import transaction

    actor = request.getfixturevalue(who)
    with transaction.atomic():
        if who in {"billing", "portal"}:
            with pytest.raises(PermissionDenied) as refusal:
                services.hold_identifier_holders(
                    actor=actor, identifiers=[(mrn, "Example source", IDENTIFIER)]
                )
            safe(refusal.value, "refusal")
            return
        held = services.hold_identifier_holders(
            actor=actor, identifiers=[(mrn, "Example source", IDENTIFIER)]
        )
    assert held is None


def test_the_age_formatters_are_pure_and_give_no_date():
    born, day = date(2024, 12, 25), date(2025, 1, 1)
    bound = ages.range_upper_years(born, day)
    assert bound == 1 and ages.age_range(bound) == "Under 2 years"
    assert ages.age_text(born, day) == "Under 2 years"
    assert ages.age_text(born, day, precise=True) == "7 days"
    assert ages.age_range(None) == "" and ages.range_upper_years(None, day) is None


def test_history_attribution_names_the_actor_only(keeper, sample):
    entries = history.patient_history(keeper, sample.pk)
    actor = entries[0]["actor"]
    assert isinstance(actor, history.Attribution)
    assert actor.get_full_name() == actor.get_username() == str(actor) == actor.name
    safe(entries, "history")


def test_form_errors_are_messages_only():
    from patients.forms import FindForm, messages_only

    typed = "Example-Proof-" + "q" * 400
    form = FindForm({"find-text": typed}, prefix="find")
    assert not form.is_valid()
    safe(form.errors.as_data(), "find errors")
    assert typed not in repr(form.errors.as_data())
    form.add_error(None, ValidationError("Example rule", code="rule", params={"value": typed}))
    added = form.errors.as_data()["__all__"][0]
    assert (added.message, added.code, added.params) == ("Example rule", "rule", None)
    error = messages_only({"value": ValidationError("Kept", params={"value": typed})})
    assert error.error_dict["value"][0].params is None
