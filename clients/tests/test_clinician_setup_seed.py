"""The starter identifier schemes `setup_lab` adds and the demonstration clinicians `seed_demo`
records (clients.setup, clients.seed). Synthetic data only."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from django.utils import timezone

from accounts.setup import REASON, setup_lab
from clients import setup as scheme_setup
from clients.models import (
    Client,
    Clinician,
    ClinicianAffiliation,
    ClinicianIdentifier,
    IdentifierScheme,
)
from clients.setup import STARTER_SCHEMES, load_starter_schemes, pending
from core.models import AuditEvent

from .clinician_support import payload_text
from .conftest import PASSWORD

pytestmark = pytest.mark.django_db

STARTER_CODES = {"NPN", "REG", "CLIENT"}
CLINICIAN_TYPES = (
    "clients.clinician",
    "clients.clinicianidentifier",
    "clients.clinicianaffiliation",
)


def first_run(**extra):
    args = {
        "lab_name": "Example Reference Laboratory",
        "username": "owner",
        "email": "owner@example.invalid",
        "password": PASSWORD,
    }
    return setup_lab(**{**args, **extra})


def clinician_schemes():
    """The clinician schemes: setup and the seed also add patient schemes (patients.setup), which
    these tests do not count."""
    return IdentifierScheme.objects.filter(kind=IdentifierScheme.Kind.CLINICIAN)


def scheme_events():
    """The audit events of clinician schemes."""
    return list(
        AuditEvent.objects.filter(
            object_type="clients.identifierscheme",
            object_id__in=[str(pk) for pk in clinician_schemes().values_list("pk", flat=True)],
        ).order_by("occurred_at", "pk")
    )


# --- setup_lab ---------------------------------------------------------------------------------


def test_setup_adds_the_three_starter_schemes_audited_and_attributed():
    result = first_run()
    schemes = clinician_schemes()
    assert {scheme.code for scheme in schemes} == STARTER_CODES
    assert all(scheme.is_active and scheme.kind == "clinician" for scheme in schemes)
    assert all(scheme.description for scheme in schemes)
    assert any("Added 3 starter identifier schemes" in message for message in result.messages)
    assert not result.warnings
    events = scheme_events()
    assert [event.action for event in events] == ["identifier_scheme.created"] * 3
    assert {event.actor.username for event in events} == {"owner"}
    assert {event.reason for event in events} == {REASON}
    assert {event.after["code"] for event in events} == STARTER_CODES
    assert {int(event.object_id) for event in events} == {scheme.pk for scheme in schemes}


def test_a_rerun_adds_nothing():
    first_run()
    before = (IdentifierScheme.objects.count(), AuditEvent.objects.count())
    assert not pending()
    result = first_run(password="a-different-passphrase-55")
    assert not result.changed
    assert (IdentifierScheme.objects.count(), AuditEvent.objects.count()) == before


def test_a_scheme_the_laboratory_retired_or_renamed_is_not_added_again():
    first_run()
    IdentifierScheme.objects.filter(code="NPN").update(is_active=False)
    IdentifierScheme.objects.filter(code="REG").update(name="Licence number", description="Ours")
    before = {s.code: (s.name, s.description, s.is_active) for s in clinician_schemes()}
    result = first_run()
    assert not result.changed and not pending()
    assert clinician_schemes().count() == 3
    assert {s.code: (s.name, s.description, s.is_active) for s in clinician_schemes()} == (before)
    assert len(scheme_events()) == 3


def test_setup_adds_only_the_starters_the_laboratory_does_not_have():
    IdentifierScheme.objects.create(code="NPN", name="Our provider number")  # by code
    IdentifierScheme.objects.create(code="MINE", name="PROFESSIONAL registration NUMBER")  # by name
    result = first_run()
    assert set(clinician_schemes().values_list("code", flat=True)) == {"NPN", "MINE", "CLIENT"}
    assert any("Added 1 starter identifier scheme" in message for message in result.messages)
    assert IdentifierScheme.objects.get(code="NPN").name == "Our provider number"
    assert IdentifierScheme.objects.get(code="MINE").name == "PROFESSIONAL registration NUMBER"
    assert [event.after["code"] for event in scheme_events()] == ["CLIENT"]


@pytest.mark.parametrize("is_active", [True, False], ids=["active", "retired"])
def test_setup_preserves_local_names_and_renamed_codes_on_every_rerun(is_active):
    local_name = "CLİENT'S OWN NUMBER"  # U+0130, Latin capital I with dot above
    local = IdentifierScheme.objects.create(code="OWN", name=local_name, is_active=is_active)
    renamed = IdentifierScheme.objects.create(code="REG", name="Local registration")
    with connection.cursor() as cursor:
        cursor.execute("SELECT lower(%s) = lower(%s)", [local_name, "Client's own number"])
        (same_name,) = cursor.fetchone()

    assert not first_run().warnings  # NPN is free, so setup calls the loader.
    expected = {"NPN"} if same_name else {"NPN", "CLIENT"}
    assert {event.after["code"] for event in scheme_events()} == expected
    assert not pending()
    before = AuditEvent.objects.count()
    for result in (setup_lab(), setup_lab(username="owner")):
        assert not result.warnings and not result.changed
    assert AuditEvent.objects.count() == before
    local.refresh_from_db()
    renamed.refresh_from_db()
    assert (local.name, local.is_active) == (local_name, is_active)
    assert renamed.name == "Local registration"


@pytest.mark.parametrize(
    ("local_name", "starter_name"),
    [("ΟΣ", "Οσ"), ("Οσ", "ΟΣ"), ("ΟΣ", "Ος"), ("İ", "i\u0307")],
    ids=["stored-capital-sigma", "starter-capital-sigma", "final-sigma", "combining-dot"],
)
def test_pending_and_loading_follow_postgresql_lower_on_both_names(
    make_user, monkeypatch, local_name, starter_name
):
    actor = make_user("starter-admin", "admin")
    IdentifierScheme.objects.create(code="OWN", name=local_name)
    monkeypatch.setattr(scheme_setup, "STARTER_SCHEMES", ({"code": "NEW", "name": starter_name},))
    # Read the database's answer so the test also holds on installations with another locale.
    with connection.cursor() as cursor:
        cursor.execute("SELECT lower(%s) <> lower(%s)", [local_name, starter_name])
        (name_is_free,) = cursor.fetchone()
    assert pending() == name_is_free
    created, skipped = load_starter_schemes(actor=actor, reason="Setup")
    assert not skipped
    assert [s.code for s in created] == (["NEW"] if name_is_free else [])
    assert len(scheme_events()) == len(created)
    assert not pending()
    assert load_starter_schemes(actor=actor, reason="Setup") == ([], [])


def test_an_existing_laboratory_gets_the_starters_only_when_an_administrator_is_named():
    first_run()
    IdentifierScheme.objects.all().update(is_active=False)  # nothing to add: all kept
    assert not pending()
    # A laboratory set up before this item has none: simulate by an empty table.
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("TRUNCATE clients_identifierscheme CASCADE")
    assert pending()
    result = setup_lab(lab_name="Example Reference Laboratory")
    assert any("starter identifier schemes were not loaded" in w for w in result.warnings)
    assert not IdentifierScheme.objects.exists()
    result = setup_lab(username="owner")
    assert clinician_schemes().count() == 3 and result.changed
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
    assert set(IdentifierScheme.objects.values_list("code", flat=True)) == {"OK1", "OK2"}
    assert len(scheme_events()) == 2


def test_the_starter_list_is_the_three_schemes_the_roadmap_names():
    assert {row["code"] for row in STARTER_SCHEMES} == STARTER_CODES
    assert len({row["name"].lower() for row in STARTER_SCHEMES}) == 3


# --- seed_demo ---------------------------------------------------------------------------------


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)

    def seed():
        out = StringIO()
        call_command("seed_demo", verbosity=0, stdout=out)
        return out.getvalue()

    return seed


def test_the_demo_seed_records_marked_clinicians_through_the_audited_services(demo):
    demo()
    assert {scheme.code for scheme in clinician_schemes()} == STARTER_CODES
    assert {event.actor.username for event in scheme_events()} == {"demo_supervisor"}

    clinicians = list(Clinician.objects.all())
    assert len(clinicians) == 7
    assert all(clinician.family_name.startswith("Example-") for clinician in clinicians)
    assert all("Synthetic" in clinician.notes for clinician in clinicians)
    assert all(clinician.created_by.username == "demo_client_services" for clinician in clinicians)
    assert all(clinician.created_at <= timezone.now() for clinician in clinicians)
    assert all(
        clinician.email.endswith(".example.invalid") or not clinician.email
        for clinician in clinicians
    )
    assert all(clinician.affiliations.filter(is_active=True).exists() for clinician in clinicians)
    assert all(link.client.account_number.startswith("EX") for link in _links())
    assert Clinician.objects.filter(is_active=False).count() == 1  # retired from practice

    clinician_events = AuditEvent.objects.filter(object_type__in=CLINICIAN_TYPES)
    assert {event.actor.username for event in clinician_events} == {"demo_client_services"}
    assert {event.action for event in clinician_events} >= {
        "clinician.created",
        "clinician_affiliation.added",
        "clinician_identifier.added",
        "clinician_identifier.updated",
        "clinician.updated",
    }


def _links():
    return list(ClinicianAffiliation.objects.select_related("client"))


def test_the_demo_seed_has_one_confirmed_duplicate_and_one_deactivated_identifier(demo):
    demo()
    confirmed = [
        event
        for event in AuditEvent.objects.filter(object_type__in=CLINICIAN_TYPES)
        if event.after.get("confirmed_duplicate_of")
    ]
    assert len(confirmed) == 1
    (event,) = confirmed
    assert event.action == "clinician_identifier.added"
    holder = Clinician.objects.get(pk=event.after["confirmed_duplicate_of"][0])
    newcomer = ClinicianIdentifier.objects.get(pk=int(event.object_id)).clinician
    assert holder != newcomer and holder.family_name.startswith("Example-")
    # They share a client's own number at different clients.
    shared = ClinicianIdentifier.objects.get(pk=int(event.object_id))
    assert shared.scheme.code == "CLIENT"
    assert holder.identifiers.filter(scheme=shared.scheme, value_key=shared.value_key).exists()

    inactive = ClinicianIdentifier.objects.filter(is_active=False)
    assert inactive.count() == 1
    wrong = inactive.get()
    assert wrong.clinician.identifiers.filter(scheme=wrong.scheme, is_active=True).exists()
    updates = AuditEvent.objects.filter(action="clinician_identifier.updated")
    assert updates.count() == 1 and "Demonstration seed" in updates.get().reason


def test_the_demo_seed_audit_holds_no_clinician_name_contact_or_identifier(demo):
    demo()
    text = payload_text(*AuditEvent.objects.filter(object_type__in=CLINICIAN_TYPES))
    hidden = []
    for clinician in Clinician.objects.all():
        hidden += [
            clinician.family_name,
            clinician.given_names,
            clinician.phone,
            clinician.fax,
            clinician.email,
            clinician.urgent_contact_note,
        ]
    hidden += [identifier.value for identifier in ClinicianIdentifier.objects.all()]
    hidden = {value for value in hidden if value}
    assert len(hidden) > 30
    assert not [value for value in hidden if value in text]
    assert "Example-" not in text


def test_a_second_seed_adds_no_clinician_and_no_scheme(demo):
    demo()
    counts = (
        Clinician.objects.count(),
        ClinicianIdentifier.objects.count(),
        IdentifierScheme.objects.count(),
        AuditEvent.objects.filter(object_type__in=CLINICIAN_TYPES).count(),
        len(scheme_events()),
    )
    demo()
    assert counts == (
        Clinician.objects.count(),
        ClinicianIdentifier.objects.count(),
        IdentifierScheme.objects.count(),
        AuditEvent.objects.filter(object_type__in=CLINICIAN_TYPES).count(),
        len(scheme_events()),
    )


def test_the_seed_leaves_out_clinicians_whose_scheme_the_laboratory_retired(demo):
    """Each record stands or falls alone, and the seed never changes the laboratory's own scheme."""
    IdentifierScheme.objects.create(code="NPN", name="Our provider number", is_active=False)
    message = demo()
    schemes = {scheme.code: scheme for scheme in clinician_schemes()}
    assert set(schemes) == STARTER_CODES  # NPN was not added again
    assert (schemes["NPN"].name, schemes["NPN"].is_active) == ("Our provider number", False)
    assert schemes["NPN"].revision == 1
    names = set(Clinician.objects.values_list("family_name", flat=True))
    assert names == {"Example-Moreno", "Example-Novak"}  # those whose first identifier is not NPN
    assert not ClinicianIdentifier.objects.filter(scheme__code="NPN").exists()
    assert "Left out 5 demonstration clinicians" in message
    # What a left-out clinician started leaves nothing behind.
    assert not AuditEvent.objects.filter(
        object_type="clients.clinician", action="clinician.created"
    ).exclude(object_id__in=[str(pk) for pk in Clinician.objects.values_list("pk", flat=True)])


def test_the_seed_adds_no_clinician_when_the_laboratory_already_has_organizations(demo):
    Client.objects.create(name="Example Existing Practice")
    demo()
    assert not Clinician.objects.exists()
    assert {scheme.code for scheme in clinician_schemes()} == STARTER_CODES
