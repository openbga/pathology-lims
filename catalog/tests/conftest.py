import pytest
from django.contrib.auth.models import Group

from accounts.models import User
from catalog.models import CaseKind, CaseType, Fixative, Priority, Procedure, SexValue, Stain
from catalog.revisions import freeze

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


@pytest.fixture
def surgical(db):
    return CaseType.objects.create(
        code="SURG", name="Surgical pathology", kind=CaseKind.SURGICAL, prefix="S"
    )


@pytest.fixture
def punch(db):
    return Procedure.objects.create(code="PUNCH", name="Punch biopsy")


@pytest.fixture
def formalin(db):
    return Fixative.objects.create(code="NBF", name="10% neutral buffered formalin")


@pytest.fixture
def priorities(db):
    return {
        "routine": Priority.objects.create(
            code="ROUTINE", name="Routine", position=10, is_default=True
        ),
        "rush": Priority.objects.create(code="RUSH", name="Rush", position=20),
        "stat": Priority.objects.create(code="STAT", name="STAT", position=30),
    }


@pytest.fixture
def sex_values(db):
    return {
        "female": SexValue.objects.create(code="F", name="Female", position=10),
        "male": SexValue.objects.create(code="M", name="Male", position=20),
        "unknown": SexValue.objects.create(
            code="U", name="Unknown", position=90, means_unknown=True
        ),
    }


def _stain(code, name, kind, creator, **extra):
    """A stain with its first revision, made as a migration or the seed would: no audit event."""
    stain = Stain.objects.create(code=code, name=name, kind=kind, **extra)
    freeze(stain, actor=creator, reason="Seeded")
    return stain


@pytest.fixture
def stains(db, make_user):
    creator = make_user("seeder")
    return {
        "he": _stain("HE", "Hematoxylin and eosin", "routine", creator, is_default=True),
        "pas": _stain("PAS", "Periodic acid-Schiff", "special", creator, needs_control=True),
        "ck7": _stain("CK7", "Cytokeratin 7", "ihc", creator),
    }


@pytest.fixture
def existing(surgical, punch, formalin, priorities, sex_values, stains):
    """One existing, active, unmarked record of each kind, by kind key."""
    return {
        "case_type": surgical,
        "procedure": punch,
        "fixative": formalin,
        "priority": priorities["rush"],
        "sex_value": sex_values["male"],
        "stain": stains["pas"],
    }


@pytest.fixture
def portal_user(make_user, db):
    from clients.models import Client

    clinic = Client.objects.create(name="Example Clinic", account_number="EXCLIN")
    return make_user("portal", client=clinic)
