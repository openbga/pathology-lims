"""Review round 1 of Patients and their identifiers (.local review report R02, R11, R12, R18, R19,
R20): setup, the demonstration seed and its reset. The reviewer's proving tests, kept as regression
tests, with the cases next to each."""

import re
from datetime import timedelta
from io import StringIO
from queue import Queue
from time import monotonic, sleep

import pytest
from django.core.management import call_command
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import PATIENT_CAPABILITY, has_capability
from accounts.setup import setup_lab
from catalog.models import SexValue
from catalog.selectors import unknown_sex_value
from clients.models import IdentifierScheme
from core.management.commands import seed_demo
from patients.ages import lab_today, years_before
from patients.forms import PatientForm
from patients.models import Patient
from patients.seed import DEMO_PATIENTS
from patients.services import create_patient

from .conftest import PASSWORD
from .test_database import Worker

pytestmark = pytest.mark.django_db
SEEDED = len(DEMO_PATIENTS)


@pytest.fixture
def seed(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)

    def run(name="seed_demo", **options):
        output = StringIO()
        call_command(name, stdout=output, stderr=output, **options)
        return output.getvalue()

    return run


# --- R02: setup and the seed bring what the first patient needs --------------------------------


def test_setup_lab_offers_unknown_sex_on_the_first_registration():
    result = setup_lab(
        lab_name="Example Review Laboratory",
        username="review-owner",
        email="owner@example.invalid",
        password=PASSWORD,
    )
    offered = PatientForm().fields["sex"].queryset
    assert offered.filter(means_unknown=True).exists() and unknown_sex_value() in offered
    assert set(IdentifierScheme.objects.filter(kind="patient").values_list("code", flat=True)) == {
        "MRN",
        "HEALTH",
    }
    assert any("starter patient identifier schemes" in message for message in result.messages)
    # The first patient can be recorded with nothing but the starter.
    owner = User.objects.get(username="review-owner")
    owner.user_permissions.add(seed_demo.patient_capability())
    patient = create_patient(
        actor=owner,
        sex=unknown_sex_value(),
        identifiers=[(IdentifierScheme.objects.get(kind="patient", code="MRN"), "", "DEMO-1")],
    )
    assert patient.number == "PT-000001"


def test_fresh_demo_has_the_advertised_patients(seed):
    output = seed()
    assert Patient.objects.count() == SEEDED, output
    assert "Left out" not in output
    assert Patient.objects.filter(is_demonstration=True).count() == SEEDED


def test_reset_rebuilds_the_advertised_patient_examples(seed, monkeypatch):
    seed()
    assert Patient.objects.count() == SEEDED
    # A visitor's patient, which the reset removes with the rest.
    create_patient(
        actor=User.objects.get(username="demo_client_services"),
        sex=SexValue.objects.get(code="F"),
        family_name="Zzvisitor",
    )
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    output = seed("reset_demo", interactive=False)
    assert Patient.objects.count() == SEEDED, output
    assert not Patient.objects.filter(family_name="Zzvisitor").exists()
    assert Patient.objects.order_by("pk").first().number == "PT-000001"


# --- R12: each patient of the seed stands or falls alone ---------------------------------------


def test_prior_demo_grants_preserved_and_unaffected_examples_load(seed):
    # The seed's accounts made, with no patient yet (the patients' step left out this once).
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("patients.seed.seed_records", lambda ctx: None)
        seed()
    supervisor = User.objects.get(username="demo_supervisor")
    supervisor.user_permissions.remove(seed_demo.patient_capability())
    output = seed()
    assert not has_capability(supervisor, PATIENT_CAPABILITY)
    # Only the patient whose example needs a correction by the supervisor is left out.
    assert Patient.objects.count() == SEEDED - 1
    assert not Patient.objects.filter(family_name="Demo-Fairweather").exists()
    assert "Left out 1 demonstration patients" in output


def test_a_seed_account_without_its_role_leaves_out_every_patient_and_fails_nothing(seed):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("patients.seed.seed_records", lambda ctx: None)
        seed()
    User.objects.get(username="demo_client_services").groups.clear()
    output = seed()
    assert not Patient.objects.exists()
    assert f"Left out {SEEDED} demonstration patients" in output


# --- R11: the seed sees a patient recorded meanwhile -------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_demo_seed_respects_a_first_manual_registration_committing_during_seed(
    monkeypatch, keeper, female
):
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)

    def demo_seed():
        out = StringIO()
        call_command("seed_demo", stdout=out, stderr=out, verbosity=0)
        return out.getvalue()

    # A first seed without its patients, so the demonstration's accounts and lists exist.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("patients.seed.seed_records", lambda ctx: None)
        demo_seed()
    assert not Patient.objects.exists()
    pid = Queue()

    def seed_session():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            pid.put(cursor.fetchone()[0])
        return demo_seed()

    with transaction.atomic():
        first = create_patient(actor=keeper, sex=female, family_name="Demo-Manual")
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            our_pid = cursor.fetchone()[0]
        worker = Worker(seed_session).start()
        seed_pid = pid.get(timeout=10)
        deadline = monotonic() + 20
        with connection.cursor() as cursor:
            while monotonic() < deadline:
                cursor.execute("SELECT pg_blocking_pids(%s)", [seed_pid])
                if our_pid in cursor.fetchone()[0]:
                    break
                sleep(0.02)
            else:
                pytest.fail("The seed did not wait for the registration under way")
    result = worker.join(60)
    assert isinstance(result, str), type(result).__name__
    assert Patient.objects.filter(pk=first.pk).exists()
    assert Patient.objects.count() == 1


# --- R18: a seeded patient is marked as a demonstration record wherever it is shown ------------


def row_texts(body):
    return [
        re.sub(r"<[^>]*>", " ", row).lower()
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", body, re.S)
        if "PT-" in row
    ]


def test_seeded_patients_are_labelled_on_number_only_rows(client, seed):
    seed()
    assert Patient.objects.count() == SEEDED
    client.force_login(User.objects.get(username="demo_billing"))
    listed = row_texts(client.get(reverse("patients:list")).content.decode())
    assert len(listed) == SEEDED and all("demonstration" in row for row in listed)
    patient = Patient.objects.filter(is_active=True).order_by("pk").first()
    page = client.get(reverse("patients:detail", args=[patient.pk])).content.decode()
    assert "Demonstration record" in page
    found = client.post(
        reverse("patients:find"), {"search": "identifier", "find-text": patient.number}
    )
    assert all("demonstration" in row for row in row_texts(found.content.decode()))


def test_a_patient_recorded_by_staff_is_not_marked(client, keeper, female):
    patient = create_patient(actor=keeper, sex=female, family_name="Zzreal")
    assert not patient.is_demonstration
    client.force_login(keeper)
    listed = row_texts(client.get(reverse("patients:list")).content.decode())
    assert listed and not any("demonstration" in row for row in listed)
    # The mark is the seed's alone and never changes.
    with pytest.raises(Exception, match="demonstration record"):
        with transaction.atomic():
            Patient.objects.filter(pk=patient.pk).update(is_demonstration=True)


# --- R19: the announcement checks the access in force -----------------------------------------


def test_announced_authority_matches_an_ended_grant(seed):
    seed()
    user = User.objects.get(username="demo_pathologist")
    user.credentials_locked = True
    user.save(update_fields=["credentials_locked"])
    assert not seed_demo._authority_problems(user)
    CapabilityEnd.objects.create(
        user=user,
        permission=seed_demo.patient_capability(),
        ends_at=timezone.now() - timedelta(days=1),
    )
    assert not has_capability(user, PATIENT_CAPABILITY)
    assert seed_demo._authority_problems(user), "Announcement check accepted expired access"


def test_announced_authority_notices_an_extra_direct_permission(seed):
    from django.contrib.auth.models import Permission

    seed()
    user = User.objects.get(username="demo_billing")
    user.credentials_locked = True
    user.save(update_fields=["credentials_locked"])
    assert not seed_demo._authority_problems(user)
    user.user_permissions.add(Permission.objects.get(codename="view_auditevent"))
    assert seed_demo._authority_problems(user)


# --- R20: relative demonstration dates count from the laboratory's day -------------------------


def test_relative_demo_birth_dates_use_the_registration_day(seed, monkeypatch):
    today = lab_today()
    # The two clocks can disagree at midnight; the grant-end helper takes the later day.
    monkeypatch.setattr(seed_demo, "later_today", lambda: today + timedelta(days=1))
    seed()
    infant = Patient.objects.get(family_name="Demo-Patel")
    estimated = Patient.objects.get(birth_date_estimated=True)
    assert (infant.birth_date, estimated.birth_date) == (
        today - timedelta(days=130),
        years_before(today, 67),
    )
