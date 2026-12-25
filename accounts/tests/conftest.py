import pytest
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType

import accounts.roles
from accounts.models import User

PASSWORD = "test-password-729!"
EXAMPLE_CAPABILITY = "example_capability"


@pytest.fixture
def make_user(db):
    def make(name, *roles, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


def declare_capabilities(monkeypatch, labels, *, account_page=False):
    """Declare capabilities for one test, with their permissions, beside the frame's one
    (accounts.roles.CAPABILITIES): a test of the explicit-grant mechanism adds its own.
    With `account_page`, the account page of the admin console also gets the last-day fields and
    the fieldset it shows once a release defines a capability (they are built when the module is
    imported). Returns {codename: Permission}."""
    from accounts import admin as account_admin

    content_type = ContentType.objects.get_for_model(User)
    for codename, label in labels.items():
        monkeypatch.setitem(accounts.roles.CAPABILITIES, codename, label)
    permissions = {
        codename: Permission.objects.get_or_create(
            codename=codename, content_type=content_type, defaults={"name": label}
        )[0]
        for codename, label in labels.items()
    }
    if account_page:
        form = account_admin.AccountChangeForm
        for name, field in account_admin.capability_end_fields().items():
            monkeypatch.setitem(form.base_fields, name, field)
            monkeypatch.setitem(form.declared_fields, name, field)
        names = tuple(
            name
            for codename in labels
            for name in (
                account_admin.end_field(codename),
                account_admin.shown_field(codename),
            )
        )
        fieldsets = list(account_admin.AccountAdmin.fieldsets)
        position = [title for title, _options in fieldsets].index("Important dates")
        fieldsets.insert(position, ("Capability end dates", {"fields": names}))
        monkeypatch.setattr(account_admin.AccountAdmin, "fieldsets", tuple(fieldsets))
    return permissions


@pytest.fixture
def capability(db, monkeypatch):
    """The example capability's permission (declared for this test)."""
    return declare_capabilities(monkeypatch, {EXAMPLE_CAPABILITY: "Can do an example"})[
        EXAMPLE_CAPABILITY
    ]


# Single sign-on (accounts.single_sign_on) against a local OpenID Connect provider
# (accounts/tests/oidc_provider.py), on 127.0.0.1 in this process.
SSO_SUBJECT = "248289761001"


@pytest.fixture
def provider(settings, monkeypatch):
    """A running local provider (https, with its own certificate authority, which Requests is
    told to trust), and the deployment settings that configure it."""
    from accounts import single_sign_on

    from .oidc_provider import CLIENT_ID, CLIENT_SECRET, Provider

    with Provider() as running:
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", running.ca_file)
        settings.SINGLE_SIGN_ON = True
        settings.OIDC_ISSUER = running.issuer
        settings.OIDC_CLIENT_ID = CLIENT_ID
        settings.OIDC_CLIENT_SECRET = CLIENT_SECRET
        settings.OIDC_PROVIDER_NAME = "Example Identity"
        settings.OIDC_SCOPES = ["openid", "profile", "email"]
        settings.OIDC_TOKEN_AUTH_METHOD = "client_secret_basic"
        settings.OIDC_PROMPT = "login"
        settings.OIDC_ENDPOINT_HOSTS = []
        settings.OIDC_SECOND_FACTOR_AT_PROVIDER = False
        # The deployment's public address, from which the redirect address is built: the test
        # client's own host.
        settings.PUBLIC_URL = "https://testserver"
        running.next_subject = SSO_SUBJECT
        running.claims[SSO_SUBJECT] = {"preferred_username": "pat.example"}
        single_sign_on.reset()
        yield running
        single_sign_on.reset()


@pytest.fixture
def staff(make_user):
    """A staff account (a histotechnologist) for the single sign-on tests."""
    return make_user("quillon-owner", "histotechnologist")
