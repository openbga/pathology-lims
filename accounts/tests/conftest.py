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
