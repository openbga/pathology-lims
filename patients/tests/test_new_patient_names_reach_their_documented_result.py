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
        "is_demonstration",
    }
    safe(held, "case patient")


@pytest.mark.parametrize(
    "who", ["billing", "portal", "histotechnologist", "keeper_without_grant", "keeper"]
)
def test_hold_patients_for_move_gives_a_keeper_both_patients_and_refuses_others(
    request, who, sample, keeper, female
):
    from django.db import transaction

    from .support import record_patient

    other = record_patient(keeper, female, family_name="Zzsecond")
    actor = request.getfixturevalue(who)
    move = {
        "left_id": sample.pk,
        "joined_id": other.pk,
        "collected_on": date(2025, 3, 14),
        "left_revision": sample.revision,
        "joined_revision": other.revision,
        "demonstration": False,
    }
    with transaction.atomic():
        if who in {"billing", "portal", "histotechnologist"}:
            with pytest.raises(PermissionDenied) as refusal:
                services.hold_patients_for_move(actor=actor, **move)
            safe(refusal.value, "refusal")
            return
        left, joined = services.hold_patients_for_move(actor=actor, **move)
    assert isinstance(left, selectors.CasePatient) and isinstance(joined, selectors.CasePatient)
    assert (left.pk, joined.pk) == (sample.pk, other.pk)
    safe(left, "patient left")
    safe(joined, "patient joined")


def test_record_case_move_names_the_case_and_both_patients_by_number_only(keeper, female, sample):
    from django.db import transaction

    from core.models import AuditEvent

    from .support import record_patient

    other = record_patient(keeper, female, family_name="Zzsecond")
    facts = [
        selectors.CasePatient(p.pk, p.number, p.revision, female.pk, female.name, None, False)
        for p in (sample, other)
    ]
    with transaction.atomic():
        done = services.record_case_move(
            actor=keeper,
            case_number="S26-000001",
            case_demonstration=False,
            left=facts[0],
            joined=facts[1],
            reason="Moved by mistake",
        )
    assert done is None
    for action, patient in (
        ("patient.case_moved_away", sample),
        ("patient.case_moved_here", other),
    ):
        event = AuditEvent.objects.get(action=action, object_id=str(patient.pk))
        assert event.after["case"] == "S26-000001"
        assert (event.after["from_patient"], event.after["to_patient"]) == (
            sample.number,
            other.number,
        )
        safe(event.after, action)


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


@pytest.mark.parametrize("who", ["billing", "portal", "keeper_without_grant", "keeper"])
def test_possible_duplicates_gives_a_holder_numbers_only_and_refuses_others(
    request, who, sample, keeper, female, mrn
):
    """The possible duplicates list exists for holders of the capability
    only (rule 5), and hands out PatientFacts and the scheme's name, never a name, date of birth
    or identifier value."""
    from patients.models import PatientIdentifier

    twin = record_patient(keeper, female, [])
    PatientIdentifier.objects.create(
        patient_id=twin.pk, scheme=mrn, issuer="Example source", value=IDENTIFIER
    )
    actor = request.getfixturevalue(who)
    if who != "keeper":
        with pytest.raises(PermissionDenied) as refusal:
            selectors.possible_duplicates(actor)
        safe(refusal.value, "refusal")
        return
    groups = selectors.possible_duplicates(actor)
    assert groups and {field.name for field in fields(groups[0])} == {
        "basis",
        "scheme",
        "patients",
    }
    pair = next(group for group in groups if group.basis == "identifier")
    assert {row.pk for row in pair.patients} == {sample.pk, twin.pk}
    assert pair.scheme == mrn.name
    safe(groups, "possible duplicates")
