"""Fixtures for the case tests: accounts by role, the laboratory's reference rows, a client
organization with a site and a clinician, and patients. Synthetic data only."""

from datetime import date, timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.utils import timezone

from accounts.models import User
from accounts.roles import PATIENT_CAPABILITY
from catalog.models import CaseType, Fixative, Priority, Procedure, SexValue
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation, IdentifierScheme
from patients.models import Patient
from patients.services import create_patient

PASSWORD = "test-password-729!"


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def make_user(db):
    """An account with `roles`; `grant=True` gives it Can view patient information directly."""

    def make(name, *roles, grant=False, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        if grant:
            user.user_permissions.add(
                Permission.objects.get(
                    codename=PATIENT_CAPABILITY, content_type__app_label="accounts"
                )
            )
        return user

    return make


@pytest.fixture
def accessioner(make_user):
    """Client services without the patient permission: accessions cases."""
    return make_user("accessioner", "client_services")


@pytest.fixture
def viewer_accessioner(make_user):
    """Client services with Can view patient information."""
    return make_user("accessioner-viewer", "client_services", grant=True)


@pytest.fixture
def supervisor(make_user):
    return make_user("super", "supervisor", grant=True)


@pytest.fixture
def histotechnologist(make_user):
    return make_user("histo", "histotechnologist")


@pytest.fixture
def pathologist(make_user):
    return make_user("patho", "pathologist")


@pytest.fixture
def billing(make_user):
    return make_user("billing", "billing")


@pytest.fixture
def female(db):
    return SexValue.objects.create(code="F", name="Female", position=10)


@pytest.fixture
def unknown_sex(db):
    return SexValue.objects.create(code="U", name="Unknown", position=90, means_unknown=True)


@pytest.fixture
def mrn(db):
    return IdentifierScheme.objects.create(kind="patient", code="MRN", name="Medical record number")


@pytest.fixture
def surgical(db):
    return CaseType.objects.create(
        code="SURG", name="Surgical pathology", kind="surgical", prefix="S"
    )


@pytest.fixture
def nongyn(db):
    return CaseType.objects.create(
        code="NONGYN", name="Non-gynecologic cytology", kind="nongyn_cytology", prefix="N"
    )


@pytest.fixture
def routine(db):
    return Priority.objects.create(code="ROUTINE", name="Routine", position=10, is_default=True)


@pytest.fixture
def stat(db):
    return Priority.objects.create(code="STAT", name="STAT", position=30)


@pytest.fixture
def punch(db):
    return Procedure.objects.create(code="PUNCH", name="Punch biopsy")


@pytest.fixture
def excision(db):
    return Procedure.objects.create(code="EXC", name="Excision")


@pytest.fixture
def formalin(db):
    return Fixative.objects.create(code="NBF", name="10% neutral buffered formalin")


@pytest.fixture
def clinic(db):
    return Client.objects.create(
        name="Example Dermatology Clinic", account_number="EXDERM", email="desk@clinic.invalid"
    )


@pytest.fixture
def other_clinic(db):
    return Client.objects.create(name="Other Example Clinic", account_number="EXOTHER")


@pytest.fixture
def clinic_site(clinic):
    return ClientSite.objects.create(client=clinic, code="NORTH", name="North office")


@pytest.fixture
def clinician(clinic):
    found = Clinician.objects.create(family_name="Examplar", given_names="Rowan", credentials="MD")
    ClinicianAffiliation.objects.create(clinician=found, client=clinic)
    return found


@pytest.fixture
def patient(supervisor, female):
    """An active patient born 1970-03-15 (invented)."""
    facts = create_patient(
        actor=supervisor,
        sex=female,
        family_name="Zzcasefamily",
        given_names="Qqcasegiven",
        birth_date=date(1970, 3, 15),
    )
    return Patient.objects.get(pk=facts.pk)


@pytest.fixture
def received():
    """A receipt time an hour ago."""
    return timezone.now() - timedelta(hours=1)


@pytest.fixture
def accession_args(clinic, surgical, routine, punch, formalin, patient, received):
    """The arguments of a valid accession of one part for `patient` (any actor)."""

    def build(**changes):
        args = {
            "client": clinic,
            "case_type": surgical,
            "patient": patient,
            "priority": routine,
            "collected_on": timezone.localdate(received),
            "received_at": received,
            "received_via": "courier",
            "parts": [
                {"site_text": "Skin, left forearm", "procedure": punch, "fixative": formalin}
            ],
        }
        args.update(changes)
        return args

    return build
