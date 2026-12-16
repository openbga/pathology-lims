import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile

from accounts.models import User
from codes.loading import read_concepts
from codes.services import create_code_system, load_concepts

PASSWORD = "test-password-729!"
KEEPERS = ("admin", "supervisor")
READ_ONLY = (
    "pathologist",
    "pathologists_assistant",
    "histotechnologist",
    "cytotechnologist",
    "client_services",
    "billing",
)


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    """Render real templates without a collectstatic manifest."""
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def make_user(db):
    def make(name, *roles, **extra):
        user = User.objects.create_user(name, f"{name}@example.invalid", PASSWORD, **extra)
        for role in roles:
            user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    return make


@pytest.fixture
def keeper(make_user):
    return make_user("keeper", "supervisor")


@pytest.fixture
def reader(make_user):
    return make_user("reader", "histotechnologist")


def csv_file(text, name="concepts.csv"):
    data = text.encode("utf-8") if isinstance(text, str) else text
    return SimpleUploadedFile(name, data, content_type="text/csv")


def read(text, name="concepts.csv"):
    return read_concepts(csv_file(text, name))


V1 = "code,display\nX-1,Invented site one\nX-2,Invented site two\nX-3,Invented site three\n"


@pytest.fixture
def system(keeper):
    return create_code_system(
        actor=keeper,
        name="Invented site codes",
        address="https://codes.example.invalid/sites",
        licence_note="The laboratory's own invented codes; no licence needed.",
    )


@pytest.fixture
def loaded(keeper, system):
    load_concepts(
        actor=keeper,
        system_id=system.pk,
        expected_revision=system.revision,
        version="v1",
        read=read(V1),
    )
    system.refresh_from_db()
    return system
