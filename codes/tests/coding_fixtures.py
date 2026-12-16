"""Fixtures of the coding tests: the report fixtures (accounts by role, a two-part case ready for
review assigned to a pathologist who may sign, with a diagnosis for each part) and a loaded code
system of invented codes. Synthetic data only."""

import pytest

from codes.models import Concept
from codes.tests.conftest import V1, read
from reports.tests.conftest import *  # noqa: F403 - the case, sign-out and report fixtures


@pytest.fixture
def codes_loaded(supervisor):  # noqa: F405
    """An invented code system loaded once (X-1, X-2, X-3), by the supervisor."""
    from codes.services import create_code_system, load_concepts

    system = create_code_system(
        actor=supervisor,
        name="Invented site codes",
        address="https://codes.example.invalid/sites",
        licence_note="The laboratory's own invented codes; no licence needed.",
    )
    load_concepts(
        actor=supervisor,
        system_id=system.pk,
        expected_revision=system.revision,
        version="v1",
        read=read(V1),
    )
    system.refresh_from_db()
    return system


def concept(system, code):
    return Concept.objects.get(system=system, code=code)


def parts_of(case):
    return list(case.parts.order_by("sequence"))


def drafts_of(case):
    from signout.models import Diagnosis

    return list(Diagnosis.objects.filter(case=case).order_by("pk"))
