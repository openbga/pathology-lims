"""Fixtures of the reportable tumor tests: a list with rules, and a case signed through the real
sign-out. Its two diagnoses are "Compound melanocytic nevus." and "Seborrheic keratosis.". Synthetic
data."""

import pytest

from codes.coding import add_diagnosis_code
from codes.tests.coding_fixtures import *  # noqa: F403 - report fixtures and a loaded code system
from codes.tests.coding_fixtures import concept, drafts_of
from reportable import services
from reportable.models import QueuedReport, RuleKind
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign

REGISTRY = "Invented state registry"
TEXT = "Melanocytic NEVUS"


@pytest.fixture(autouse=True)
def plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def tumors(supervisor):  # noqa: F405
    """An active list without rules."""
    return services.create_list(
        actor=supervisor, registry=REGISTRY, source="Invented reportable list, 2026"
    )


@pytest.fixture
def add_rules(supervisor, tumors):  # noqa: F405
    def run(values, kind=RuleKind.TEXT, system=None, found=tumors, actor=supervisor):  # noqa: F405
        return services.add_rules(
            actor=actor,
            list_id=found.pk,
            kind=kind,
            system_id=system and system.pk,
            values=values,
        )

    return run


@pytest.fixture
def code_diagnosis(signer, drafted):  # noqa: F405
    """Code the case's first diagnosis draft, before it is signed."""

    def run(system, code):
        draft = drafts_of(drafted)[0]
        return add_diagnosis_code(
            actor=signer,
            case_id=drafted.pk,
            diagnosis_id=draft.pk,
            expected_revision=draft.revision,
            concept_id=concept(system, code).pk,
        )

    return run


@pytest.fixture
def signed(synthetic_pdf, drafted, signer):  # noqa: F405
    """Sign the case and give the version."""
    return lambda: sign(signer, drafted)


@pytest.fixture
def entry(add_rules, signed):
    """The case, waiting to be reported because its text matched."""
    add_rules(TEXT)
    signed()
    return QueuedReport.objects.get()


@pytest.fixture
def worker(make_user):  # noqa: F405
    """A pathologists' assistant: works the queue, keeps no list."""
    return make_user("registrar", "pathologists_assistant")
