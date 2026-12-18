"""Synthetic cases received from a referring organization."""

import pytest

from cases.tests.conftest import *  # noqa: F403 - common accession fixtures
from catalog.models import CaseKind, CaseType
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation, OrganizationType
from custody.models import Location, LocationKind


@pytest.fixture
def referring_lab(db):
    return Client.objects.create(
        name="Example Reference Group",
        account_number="EXREF",
        organization_type=OrganizationType.REFERRING_LAB,
    )


@pytest.fixture
def referring_site(referring_lab):
    return ClientSite.objects.create(client=referring_lab, code="BLUE", name="Blue office")


@pytest.fixture
def referring_pathologist(referring_lab):
    clinician = Clinician.objects.create(family_name="Examplar", given_names="Alex")
    ClinicianAffiliation.objects.create(clinician=clinician, client=referring_lab)
    return clinician


@pytest.fixture
def consultation_type(db):
    return CaseType.objects.create(
        code="OTHER", name="Example outside review", prefix="OC", kind=CaseKind.CONSULTATION
    )


@pytest.fixture
def receiving_location(db):
    return Location.objects.create(code="ARRIVAL", name="Example desk", kind=LocationKind.OFFICE)
