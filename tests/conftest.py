import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from clients.models import Client

PASSWORD = "test-password-729!"


@pytest.fixture
def staff(db):
    def make(name, role):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD)
        group, _ = Group.objects.get_or_create(name=role)
        user.groups.add(group)
        return user

    return make


@pytest.fixture
def client_org(db):
    """A synthetic client organization."""
    return Client.objects.create(
        name="Example Clinic", account_number="EXCLIN", city="Exampleville"
    )


@pytest.fixture
def portal_user(db):
    """A client portal account of the given organization."""

    def make(client, name="portal"):
        return User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, client=client)

    return make


CAPABILITY = "sign_out_reports"


@pytest.fixture
def capability(db, monkeypatch):
    """A synthetic capability, to test the mechanism: the frame declares none (accounts.roles
    CAPABILITIES is empty). Returns the Permission, on accounts.User like a declared one."""
    from django.contrib.auth.models import Permission
    from django.contrib.contenttypes.models import ContentType

    import accounts.roles
    from accounts.models import User as AccountUser

    monkeypatch.setitem(accounts.roles.CAPABILITIES, CAPABILITY, "Sign out reports")
    return Permission.objects.create(
        content_type=ContentType.objects.get_for_model(AccountUser),
        codename=CAPABILITY,
        name="Sign out reports",
    )
