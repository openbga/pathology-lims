"""The starter patient identifier schemes `setup_lab` adds and the demonstration patients
`seed_demo` records (patients.setup, patients.seed). Synthetic data only."""

import json
from datetime import UTC, datetime
from io import StringIO

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import User
from accounts.roles import ROLES, has_capability
from accounts.setup import REASON, setup_lab
from catalog.gynecology import authority_for
from catalog.models import SexValue
from clients.models import IdentifierScheme
from core.management.commands import seed_demo
from core.models import Announcement, AuditEvent
from patients.ages import lab_today
from patients.models import Patient, PatientIdentifier, PatientNumberCounter
from patients.seed import DEMO_PATIENTS
from patients.setup import STARTER_SCHEMES, load_starter_schemes, pending

from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

STARTER_CODES = {"MRN", "HEALTH"}
PATIENT_TYPES = ("patients.patient", "patients.patientidentifier")


def first_run(**extra):
    args = {
        "lab_name": "Example Reference Laboratory",
        "username": "owner",
        "email": "owner@example.invalid",
        "password": PASSWORD,
    }
    return setup_lab(**{**args, **extra})


def patient_schemes():
    return IdentifierScheme.objects.filter(kind="patient")


def scheme_events(kind="patient"):
    found = AuditEvent.objects.filter(object_type="clients.identifierscheme")
    return [
        event for event in found.order_by("occurred_at", "pk") if event.after.get("kind") == kind
    ]


# --- setup_lab ---------------------------------------------------------------------------------


def test_setup_adds_the_two_starter_patient_schemes_audited_and_attributed():
    result = first_run()
    schemes = patient_schemes()
    assert {scheme.code for scheme in schemes} == STARTER_CODES
    assert all(scheme.is_active and scheme.description for scheme in schemes)
    assert any("Added 2 starter patient identifier schemes" in m for m in result.messages)
    assert not result.warnings
    events = scheme_events()
    assert [event.action for event in events] == ["identifier_scheme.created"] * 2
    assert {event.actor.username for event in events} == {"owner"}
    assert {event.reason for event in events} == {REASON}
    assert {event.after["code"] for event in events} == STARTER_CODES
    assert {int(event.object_id) for event in events} == {scheme.pk for scheme in schemes}
    # The clinicians' starters are added beside them, untouched.
    assert IdentifierScheme.objects.filter(kind="clinician").count() == 3


def test_the_starters_name_a_medical_record_number_and_a_health_number():
    assert {row["code"] for row in STARTER_SCHEMES} == STARTER_CODES
    assert len({row["name"].lower() for row in STARTER_SCHEMES}) == 2
    assert all(row["description"] for row in STARTER_SCHEMES)


def test_a_rerun_adds_nothing():
    first_run()
    before = (IdentifierScheme.objects.count(), AuditEvent.objects.count())
    assert not pending()
    result = first_run(password="a-different-passphrase-55")
    assert not result.changed
    assert (IdentifierScheme.objects.count(), AuditEvent.objects.count()) == before


def test_a_scheme_the_laboratory_retired_or_renamed_is_not_added_again():
    first_run()
    patient_schemes().filter(code="MRN").update(is_active=False)
    patient_schemes().filter(code="HEALTH").update(name="Insurance number", description="Ours")
    before = {s.code: (s.name, s.description, s.is_active) for s in patient_schemes()}
    result = first_run()
    assert not result.changed and not pending()
    assert patient_schemes().count() == 2
    assert {s.code: (s.name, s.description, s.is_active) for s in patient_schemes()} == before
    assert len(scheme_events()) == 2


def test_setup_adds_only_the_starters_the_laboratory_does_not_have_by_code():
    IdentifierScheme.objects.create(kind="patient", code="MRN", name="Our record number")
    assert pending()
    result = first_run()
    assert set(patient_schemes().values_list("code", flat=True)) == {"MRN", "HEALTH"}
    assert patient_schemes().get(code="MRN").name == "Our record number"
    assert any("Added 1 starter patient identifier scheme" in m for m in result.messages)
    assert [event.after["code"] for event in scheme_events()] == ["HEALTH"]


def test_setup_adds_only_the_starters_the_laboratory_does_not_have_by_name():
    IdentifierScheme.objects.create(
        kind="patient", code="MINE", name="MEDICAL RECORD NUMBER", is_active=False
    )
    assert pending()
    first_run()
    assert set(patient_schemes().values_list("code", flat=True)) == {"MINE", "HEALTH"}
    mine = patient_schemes().get(code="MINE")
    assert (mine.name, mine.is_active, mine.revision) == ("MEDICAL RECORD NUMBER", False, 1)
    assert [event.after["code"] for event in scheme_events()] == ["HEALTH"]


def test_a_clinician_scheme_of_the_same_code_or_name_does_not_stop_the_patient_starters():
    IdentifierScheme.objects.create(kind="clinician", code="MRN", name="Medical record number")
    assert pending()
    first_run()
    assert {scheme.code for scheme in patient_schemes()} == STARTER_CODES
    assert IdentifierScheme.objects.filter(code="MRN").count() == 2


def test_an_existing_laboratory_gets_the_starters_only_when_an_administrator_is_named():
    first_run()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("TRUNCATE clients_identifierscheme CASCADE")
    assert pending()
    # Through the starter registry (accounts.setup.register_starter): without an administrator
    # nothing is added, and setup says so.
    result = setup_lab(lab_name="Example Reference Laboratory")
    assert any("patient identifier schemes were not loaded" in w for w in result.warnings)
    assert not IdentifierScheme.objects.exists()
    result = setup_lab(username="owner")
    assert patient_schemes().count() == 2 and result.changed
    assert {event.actor.username for event in scheme_events()} == {"owner"}


def test_a_starter_the_laboratory_refuses_is_skipped_and_the_others_still_load(make_user):
    actor = make_user("starter-admin", "admin")
    starters = [
        {"code": "BAD CODE", "name": "Refused by the code rule", "description": ""},
        {"code": "OK1", "name": "First good", "description": "Fine"},
        {"code": "OK2", "name": "Second good", "description": ""},
    ]
    with transaction.atomic():
        created, skipped = load_starter_schemes(actor=actor, reason="Test", starters=starters)
    assert [scheme.code for scheme in created] == ["OK1", "OK2"]
    assert [name for name, _why in skipped] == ["Refused by the code rule"]
    assert set(patient_schemes().values_list("code", flat=True)) == {"OK1", "OK2"}
    assert all(scheme.kind == "patient" for scheme in created)
    assert len(scheme_events()) == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_loading_the_starters_needs_a_current_reading(make_user, isolation):
    actor = make_user("starter-admin", "admin")
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            load_starter_schemes(actor=actor, reason="Setup")
    assert not IdentifierScheme.objects.exists()


# --- seed_demo ---------------------------------------------------------------------------------


@pytest.fixture
def demo(monkeypatch, female, male, unknown):
    """Runs seed_demo with the sex values F, M and U in place (the catalog's own starter is not
    part of this branch) and returns what it printed."""
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)

    def seed():
        out = StringIO()
        call_command("seed_demo", verbosity=0, stdout=out)
        return out.getvalue()

    return seed


def patient_events():
    return AuditEvent.objects.filter(object_type__in=PATIENT_TYPES)


def test_the_demo_seed_records_the_demonstration_patients_through_the_services(demo):
    message = demo()
    assert "Left out" not in message
    patients = list(Patient.objects.all())
    total = len(DEMO_PATIENTS)
    assert len(patients) == total == 16
    assert all(patient.created_by.username == "demo_client_services" for patient in patients)
    assert all(patient.created_at <= timezone.now() for patient in patients)
    assert sorted(patient.number for patient in patients) == [
        f"PT-{n:06d}" for n in range(1, total + 1)
    ]
    assert PatientNumberCounter.objects.get().last == total
    # Every family name is marked, except the patient recorded by an identifier alone.
    unnamed = [patient for patient in patients if not patient.family_name]
    assert len(unnamed) == 1 and unnamed[0].identifiers.filter(is_active=True).count() == 1
    assert all(p.family_name.startswith("Demo-") for p in patients if p.family_name)
    # Every identifier is marked, and issued by a named, invented organization.
    identifiers = list(PatientIdentifier.objects.all())
    assert identifiers and all(i.value.startswith("DEMO") for i in identifiers)
    assert all(i.issuer.startswith("Example") for i in identifiers)
    assert {i.scheme.code for i in identifiers} == STARTER_CODES
    # Each was recorded by the client services account, but the replacement of the corrected one,
    # which the supervisor who corrected it added (patients.services.correct_identifier).
    corrector = {
        i.created_by.username
        for i in identifiers
        if i.created_by.username != "demo_client_services"
    }
    assert corrector == {"demo_supervisor"}
    assert sum(i.created_by.username == "demo_supervisor" for i in identifiers) == 1
    # Invented contact details only.
    assert all(p.phone == "" or p.phone.startswith("555-01") for p in patients)
    assert {p.sex.code for p in patients} == {"F", "M", "U"}
    # Everything stands in the past, whatever the hour.
    today = lab_today()
    assert all(p.birth_date is None or p.birth_date <= today for p in patients)
    events = patient_events()
    assert {event.actor.username for event in events if event.action == "patient.created"} == {
        "demo_client_services"
    }
    assert {event.action for event in events} >= {
        "patient.created",
        "patient.deactivated",
        "patient_identifier.added",
        "patient_identifier.corrected",
    }


def test_the_demo_seed_has_one_confirmed_duplicate_pair(demo):
    demo()
    confirmed = [e for e in patient_events() if e.after.get("confirmed_duplicate_of")]
    assert len(confirmed) == 1
    (event,) = confirmed
    assert event.action == "patient_identifier.added"
    shared = PatientIdentifier.objects.get(pk=int(event.object_id))
    holder = Patient.objects.get(pk=event.after["confirmed_duplicate_of"][0])
    assert holder != shared.patient
    assert holder.identifiers.filter(scheme=shared.scheme, value_key=shared.value_key).exists()
    held = holder.identifiers.get(scheme=shared.scheme, value_key=shared.value_key)
    assert held.issuer != shared.issuer  # two issuers gave the same number
    assert holder.family_name.startswith("Demo-") and shared.patient.family_name.startswith("Demo-")


def test_the_demo_seed_deactivates_and_replaces_one_identifier_and_one_patient(demo):
    demo()
    inactive = PatientIdentifier.objects.filter(is_active=False)
    assert inactive.count() == 1
    wrong = inactive.get()
    assert wrong.patient.identifiers.filter(scheme=wrong.scheme, is_active=True).exists()
    assert wrong.patient.identifiers.filter(scheme=wrong.scheme).count() == 2
    # One correction, not a deactivation and a separate addition: the old row says what replaced
    # it and the new one what it corrects.
    assert not patient_events().filter(action="patient_identifier.deactivated").exists()
    (event,) = patient_events().filter(action="patient_identifier.corrected")
    assert "Demonstration seed" in event.reason and event.actor.username == "demo_supervisor"
    assert event.object_id == str(wrong.pk)
    replacement = wrong.patient.identifiers.get(
        scheme=wrong.scheme, is_active=True, issuer=wrong.issuer
    )
    assert event.after["replaced_by"] == replacement.pk
    (added,) = [
        e
        for e in patient_events().filter(action="patient_identifier.added")
        if e.after.get("corrects") == wrong.pk
    ]
    assert added.object_id == str(replacement.pk) and added.actor.username == "demo_supervisor"

    assert Patient.objects.filter(is_active=False).count() == 1
    gone = Patient.objects.get(is_active=False)
    (off,) = patient_events().filter(action="patient.deactivated")
    assert off.object_id == str(gone.pk) and "Demonstration seed" in off.reason
    assert gone.revision == 2 and gone.family_name.startswith("Demo-")


def test_the_demo_seed_has_one_estimated_birth_date_and_an_infant_in_months(demo):
    demo()
    estimated = Patient.objects.filter(birth_date_estimated=True)
    assert estimated.count() == 1 and estimated.get().birth_date is not None
    from patients.ages import age_on, lab_today

    ages = [age_on(patient.birth_date, lab_today()) for patient in Patient.objects.all()]
    assert any(age and age.unit == "months" for age in ages)
    assert any(age and age.unit == "years" and age.value >= 60 for age in ages)
    assert any(patient.birth_date is None for patient in Patient.objects.all())


def test_the_demo_seed_starter_schemes_are_attributed_to_the_supervisor(demo):
    demo()
    assert {s.code for s in patient_schemes()} == STARTER_CODES
    assert {event.actor.username for event in scheme_events()} == {"demo_supervisor"}


def test_the_demo_seed_audit_holds_no_name_date_address_phone_or_identifier(demo):
    demo()
    text = " ".join(
        json.dumps([event.before, event.after, event.object_id]) for event in patient_events()
    )
    hidden = []
    for patient in Patient.objects.all():
        hidden += [
            patient.family_name,
            patient.given_names,
            patient.other_names,
            patient.address_line1,
            patient.address_line2,
            patient.city,
            patient.postal_code,
            patient.phone,
        ]
        hidden += [str(patient.birth_date)] if patient.birth_date else []
    hidden += [identifier.value for identifier in PatientIdentifier.objects.all()]
    hidden = {value for value in hidden if len(value) > 5}  # short ones are in any id
    assert len(hidden) > 20
    assert not [value for value in hidden if value in text]
    assert "Demo-" not in text and "DEMO-" not in text


def test_a_second_seed_adds_no_patient_identifier_scheme_or_event(demo):
    demo()

    def counts():
        return (
            Patient.objects.count(),
            PatientIdentifier.objects.count(),
            patient_schemes().count(),
            patient_events().count(),
            len(scheme_events()),
            PatientNumberCounter.objects.get().last,
        )

    first = counts()
    demo()
    assert counts() == first


@pytest.mark.parametrize("hour", [1, 23])
def test_the_seed_works_at_any_hour_with_nothing_in_the_future(demo, monkeypatch, hour):
    moment = datetime(2026, 12, 8, hour, 30, tzinfo=UTC)
    monkeypatch.setattr(timezone, "now", lambda: moment)
    demo()
    assert Patient.objects.count() == len(DEMO_PATIENTS)
    today = lab_today()
    assert all(p.birth_date is None or p.birth_date <= today for p in Patient.objects.all())
    assert not any(p.birth_date and p.birth_date > moment.date() for p in Patient.objects.all())


def test_without_sex_values_the_seed_records_no_patient_and_says_how_many_it_left_out(
    monkeypatch,
):
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    # The catalog's seed loads the sex values first (core.seeding.SEED_APPS): leave it out.
    monkeypatch.setattr("catalog.seed.seed_setup", lambda ctx: None)
    out = StringIO()
    call_command("seed_demo", verbosity=0, stdout=out)
    assert f"Left out {len(DEMO_PATIENTS)} demonstration patients" in out.getvalue()
    assert not Patient.objects.exists() and not PatientIdentifier.objects.exists()
    assert not patient_events().exists() and not PatientNumberCounter.objects.exists()
    # The starter schemes are configuration the seed does add.
    assert {s.code for s in patient_schemes()} == STARTER_CODES


def test_a_retired_sex_value_leaves_out_only_the_patients_that_use_it(demo, male):
    SexValue.objects.filter(pk=male.pk).update(is_active=False)
    message = demo()
    using_male = sum(1 for _details, sex, _ids in DEMO_PATIENTS if sex == "M")
    assert using_male == 7
    assert f"Left out {using_male} demonstration patients" in message
    assert Patient.objects.count() == len(DEMO_PATIENTS) - using_male
    assert not Patient.objects.filter(sex=male).exists()
    male.refresh_from_db()
    assert (male.is_active, male.revision) == (False, 1)  # the seed never changes configuration
    # What a left-out patient started leaves nothing behind.
    created = {int(e.object_id) for e in patient_events().filter(action="patient.created")}
    assert created == set(Patient.objects.values_list("pk", flat=True))
    assert sorted(Patient.objects.values_list("number", flat=True)) == [
        f"PT-{n:06d}" for n in range(1, len(DEMO_PATIENTS) + 1 - using_male)
    ]


def test_a_retired_scheme_leaves_out_the_patients_that_use_it(demo):
    IdentifierScheme.objects.create(
        kind="patient", code="HEALTH", name="Our health number", is_active=False
    )
    message = demo()
    assert {s.code for s in patient_schemes()} == STARTER_CODES  # nothing renamed or reactivated
    assert not PatientIdentifier.objects.filter(scheme__code="HEALTH").exists()
    assert "Left out 1 demonstration patients" in message
    assert Patient.objects.count() == len(DEMO_PATIENTS) - 1
    assert patient_schemes().get(code="HEALTH").revision == 1


def test_the_seed_adds_no_patient_when_the_laboratory_already_has_patients(demo, female):
    Patient.objects.create(number="PT-000500", sex=female, family_name="Zzexisting")
    demo()
    assert list(Patient.objects.values_list("family_name", flat=True)) == ["Zzexisting"]
    assert {s.code for s in patient_schemes()} == STARTER_CODES


# --- the demonstration accounts' authority -----------------------------------------------------


# Expected memberships and direct grants, independent of the seed's own role lists.
DEMO_AUTHORITY = {
    "demo_admin": ({"admin"}, {"view_patient_information"}),
    "demo_supervisor": (
        {"supervisor"},
        {
            "review_access_records",
            "review_clinical_results",
            "authorize_disposal",
            "view_patient_information",
        },
    ),
    "demo_pathologist": ({"pathologist"}, {"sign_out_cases", "view_patient_information"}),
    "demo_pathologists_assistant": ({"pathologists_assistant"}, {"view_patient_information"}),
    "demo_histotechnologist": (
        {"histotechnologist"},
        {"record_clinical_results", "view_patient_information"},
    ),
    "demo_cytotechnologist": ({"cytotechnologist"}, {"view_patient_information"}),
    "demo_client_services": ({"client_services"}, {"view_patient_information"}),
    "demo_billing": ({"billing"}, {"use_emergency_access"}),
    "demo_client": (set(), set()),
    "demo_client_site": (set(), set()),
}


def test_every_staff_demo_account_but_billing_holds_the_patient_permission(demo):
    demo()
    for role in ROLES:
        user = User.objects.get(username=f"demo_{role}")
        assert has_capability(user, "view_patient_information") is (role != "billing"), role
        assert has_capability(user, "review_access_records") is (role == "supervisor"), role
        assert not has_capability(user, "supervise_cytology")
        assert authority_for(user.pk) is None
        # The account's creation history records its exact role and every direct permission.
        event = AuditEvent.objects.get(action="account.created", object_id=str(user.pk))
        roles, capabilities = DEMO_AUTHORITY[user.username]
        assert event.after["groups"] == sorted(roles), role
        expected = sorted(f"accounts.{code}" for code in capabilities)
        assert event.after["permissions"] == expected, role
    for user in User.objects.filter(client__isnull=False):
        assert not has_capability(user, "view_patient_information")
        assert not has_capability(user, "review_access_records")
    # Granted to the accounts themselves, never to a role.
    assert (
        not User.objects.get(username="demo_supervisor")
        .groups.filter(permissions__isnull=False)
        .exists()
    )
    with pytest.raises(CommandError, match="not created by the demonstration seed"):
        call_command("seed_demo", announce_accounts=True, verbosity=0)
    assert not Announcement.objects.exists()


def test_the_announced_authority_says_the_same_and_matches_the_accounts(monkeypatch):
    # The patient fixture preloads reference data. Only an empty database can be sealed.
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", PASSWORD + "-admin")
    call_command("seed_demo", announce_accounts=True, verbosity=0)
    announced = [name for name, _ in seed_demo.ANNOUNCED_ACCOUNTS]
    assert sorted(announced) == sorted(DEMO_AUTHORITY.keys() - {"demo_admin"})
    for name, summary in seed_demo.ANNOUNCED_ACCOUNTS:
        authority = seed_demo.seeded_authority(name)
        roles, expected = DEMO_AUTHORITY[name]
        if name == "demo_pathologist":
            expected = expected | {"supervise_cytology"}
        elif name == "demo_supervisor":
            expected = expected | {"rescreen_gynecologic_cytology"}
        assert authority["gynecologic release"] == (name == "demo_cytotechnologist")
        assert authority["roles"] == roles, name
        assert authority["capabilities"] == expected, name
        assert seed_demo.held_authority(User.objects.get(username=name)) == authority, name
        assert ("reviews access" in summary) is (name == "demo_supervisor"), name
        if name in ("demo_client", "demo_client_site"):
            assert "patient" not in summary
        elif name == "demo_billing":
            assert "without patient information" in summary
        else:
            assert "patients" in summary and "sees patient information" in summary
    assert seed_demo.seeded_authority("demo_admin")["capabilities"] == {"view_patient_information"}
    assert seed_demo.seeded_authority("demo_billing")["capabilities"] == {"use_emergency_access"}
