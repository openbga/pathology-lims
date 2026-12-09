import pytest
from django.contrib.auth.models import Group, Permission

from accounts.models import User
from accounts.roles import PATIENT_CAPABILITY
from catalog.models import SexValue
from clients.models import Client, IdentifierScheme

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
def female(db):
    return SexValue.objects.create(code="F", name="Female", position=10)


@pytest.fixture
def male(db):
    return SexValue.objects.create(code="M", name="Male", position=20)


@pytest.fixture
def unknown(db):
    return SexValue.objects.create(code="U", name="Unknown", position=90, means_unknown=True)


@pytest.fixture
def mrn(db):
    return IdentifierScheme.objects.create(kind="patient", code="MRN", name="Medical record number")


@pytest.fixture
def health(db):
    return IdentifierScheme.objects.create(
        kind="patient", code="HEALTH", name="National or regional health number"
    )


@pytest.fixture
def clinician_scheme(db):
    return IdentifierScheme.objects.create(
        kind="clinician", code="NPN", name="National provider number"
    )


@pytest.fixture
def keeper(make_user):
    """Client services with the permission: may record and correct."""
    return make_user("keeper", "client_services", grant=True)


@pytest.fixture
def keeper_without_grant(make_user):
    return make_user("keeper-plain", "client_services")


@pytest.fixture
def supervisor(make_user):
    return make_user("super", "supervisor", grant=True)


@pytest.fixture
def histotechnologist(make_user):
    return make_user("histo", "histotechnologist")


@pytest.fixture
def billing(make_user):
    return make_user("billing", "billing")


@pytest.fixture
def clinic(db):
    return Client.objects.create(
        name="Example Clinic", account_number="EXCLIN", email="front@clinic.example.invalid"
    )


@pytest.fixture
def portal(make_user, clinic):
    return make_user("portal", client=clinic)
