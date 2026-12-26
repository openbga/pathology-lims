"""Fixtures for the clinical test order tests: a clinical case with a serum and a urine specimen,
and tests of the catalog. Synthetic data only."""

import pytest
from django.contrib.auth.models import Permission

from accounts.roles import RECORD_RESULTS_CAPABILITY, REVIEW_RESULTS_CAPABILITY
from cases.models import Case
from cases.services import accession_case
from cases.tests.conftest import *  # noqa: F403 - accounts, clients, patients and reference rows
from cases.tests.test_clinical_cases import clinical as clinical
from cases.tests.test_clinical_cases import clinical_args as clinical_args
from cases.tests.test_clinical_cases import serum as serum
from cases.tests.test_clinical_cases import urine as urine
from catalog.clinical_models import ClinicalSection, ResultKind, Unit
from catalog.clinical_tests import add_field, create_test


@pytest.fixture
def make_test(supervisor):
    """A test of the catalog on these specimen types, with one text result field unless not."""
    section = ClinicalSection.objects.create(code="CHEM", name="Chemistry")

    def make(code, name, *types, result=True):
        test = create_test(
            actor=supervisor, code=code, name=name, section=section, specimen_types=list(types)
        )
        if result:
            add_field(
                actor=supervisor, test_id=test.pk, code="R", name="Result", kind=ResultKind.TEXT
            )
        return test

    return make


@pytest.fixture
def glucose(make_test, serum):
    return make_test("GLU", "Glucose", serum)


@pytest.fixture
def protein(make_test, serum, urine):
    return make_test("PROT", "Protein", serum, urine)


@pytest.fixture
def case(accessioner, clinical_args):
    return Case.objects.get(pk=accession_case(actor=accessioner, **clinical_args()).pk)


@pytest.fixture
def specimen(case):
    """Part A of the case, serum."""
    return case.parts.get(designator="A")


def allow_results(user, codename=RECORD_RESULTS_CAPABILITY):
    """Give this account Can record clinical results."""
    user.user_permissions.add(
        Permission.objects.get(codename=codename, content_type__app_label="accounts")
    )
    return user


def allow_review(user):
    """Give this account Can review clinical results."""
    return allow_results(user, REVIEW_RESULTS_CAPABILITY)


@pytest.fixture
def recorder(make_user):
    """The laboratory named this person to record results: the role alone would not do."""
    return allow_results(make_user("recorder", "histotechnologist"))


@pytest.fixture
def reviewer(make_user):
    """The laboratory named this person to review results. The role reads none without the grant."""
    return allow_review(make_user("reviewer", "cytotechnologist"))


@pytest.fixture
def count(make_test, supervisor, serum):
    """A test on serum with a number in a unit, a choice and a text."""
    test = make_test("CNT", "Cell count", serum, result=False)
    unit = Unit.objects.create(code="G-L", name="Grams per liter", symbol="g/L")
    for code, name, kind, details in (
        ("HGB", "Hemoglobin", ResultKind.NUMERIC, {"unit": unit, "decimals": 1}),
        ("CLOT", "Clots", ResultKind.CHOICE, {"choices": ["None", "Present"]}),
        ("NOTE", "Comment", ResultKind.TEXT, {}),
    ):
        add_field(actor=supervisor, test_id=test.pk, code=code, name=name, kind=kind, **details)
    return test
