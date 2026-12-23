"""Fixtures of the portal order tests: a practice with two sites, a clinician linked to it, a
portal account that orders for that clinician, and a second organization. Synthetic data only."""

import datetime
import uuid

import pytest

from catalog.models import SexValue
from clients.models import ClientSite, Clinician, ClinicianAffiliation, PortalAccess
from clients.tests.conftest import *  # noqa: F403 - accounts and organizations
from portal_orders.services import submit_order
from reports.tests.conftest import lab, renderer  # noqa: F401 - the laboratory and the renderer

FAMILY, GIVEN, BORN, IDENTIFIER = "Zzquartz", "Qqcedar", datetime.date(1961, 4, 17), "ZZ-90417"
REFERENCE = "REF-77"
# What must never reach an audit payload, a staff page or an address.
PATIENT_TEXT = (FAMILY, GIVEN, "1961-04-17", IDENTIFIER)


@pytest.fixture
def north(clinic):
    return ClientSite.objects.create(
        client=clinic, code="NORTH", name="North Office", address_line1="2 Example Street"
    )


@pytest.fixture
def south(clinic):
    return ClientSite.objects.create(client=clinic, code="SOUTH", name="South Office")


@pytest.fixture
def sex(db):
    return SexValue.objects.get_or_create(code="F", defaults={"name": "Female"})[0]


def link(clinician, client, site=None):
    return ClinicianAffiliation.objects.create(clinician=clinician, client=client, site=site)


@pytest.fixture
def hale(clinic):
    clinician = Clinician.objects.create(
        family_name="Example-Hale", given_names="Avery", credentials="MD", phone="555-0150"
    )
    link(clinician, clinic)
    return clinician


@pytest.fixture
def orderer(make_user, clinic, hale, north, south):
    user = make_user("orderer", client=clinic)
    PortalAccess.objects.create(
        user=user, client=clinic, whole_organization=True, ordering_clinician=hale
    )
    return user


@pytest.fixture
def details(sex, north):
    return {
        "site": north.pk,
        "family_name": FAMILY,
        "given_names": GIVEN,
        "birth_date": BORN,
        "sex": sex.pk,
        "patient_identifier": IDENTIFIER,
        "submitter_reference": REFERENCE,
        "requested_examination": "Histologic examination",
        "collected_on": datetime.date(2026, 3, 2),
        "collected_time": datetime.time(9, 30),
        "clinical_history": "Changing pigmented lesion.",
        "clinical_diagnosis": "Atypical nevus",
        "diagnosis_codes": "EX-1, EX-2",
        "specimens": [
            {"source": "Skin of left forearm, shave", "laterality": "left", "containers": 1},
            {"source": "Skin of scalp, punch", "laterality": "", "containers": 2},
        ],
    }


@pytest.fixture
def submit(orderer, details):
    def make(actor=None, **changes):
        values = {"submission_id": uuid.uuid4(), **details, **changes}
        return submit_order(actor=actor or orderer, **values)[0]

    return make


@pytest.fixture
def viewer(make_user):
    """A receiving staff member who may see patient information."""
    from django.contrib.auth.models import Permission

    user = make_user("receiver", "client_services")
    user.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="accounts", codename="view_patient_information"
        )
    )
    return user
