"""Fixtures of the external systems tests: a case with one block and two slides, and the
laboratory's image system. Synthetic data."""

import pytest

from clients.models import IdentifierScheme
from external_systems import services
from histology.microtomy import Cut, cut_slides
from histology.models import Slide, SlideKind
from signout.tests.conftest import *  # noqa: F403 - accounts, the case and its stain

BASE = "https://images.example.org/viewer/"
IMAGE = "https://images.example.org/viewer/?id=42"
ORDER = "ord 0042/A-ü"


@pytest.fixture
def administrator(make_user):  # noqa: F405
    return make_user("keeper", "admin")


@pytest.fixture
def system(administrator):
    return services.create_system(actor=administrator, name="Slide images", address=BASE)


@pytest.fixture
def slides(histotechnologist, case, parts, grossed, he):  # noqa: F405
    """A1-1 and A1-2 of the case."""
    cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(parts[0].blocks.get(number=1).pk, 1, 2)],
        kind=SlideKind.INITIAL,
        stain=he.pk,
    )
    return list(Slide.objects.filter(part__case=case).order_by("number"))


@pytest.fixture
def add(histotechnologist, case, slides, system):  # noqa: F405
    """Link the first slide to its image."""

    def run(**changes):
        values = {
            "actor": histotechnologist,
            "case_id": case.pk,
            "slide_id": slides[0].pk,
            "system_id": system.pk,
            "address": IMAGE,
            **changes,
        }
        return services.add_image(**values)

    return run


@pytest.fixture
def change(administrator, system):
    """Edit the image system as it now stands."""

    def run(**changes):
        system.refresh_from_db()
        values = {
            "actor": administrator,
            "system_id": system.pk,
            "expected_revision": system.revision,
            "name": system.name,
            "address": system.address,
            "is_active": system.is_active,
            "reason": "Moved",
            **changes,
        }
        return services.update_system(**values)

    return run


@pytest.fixture
def order_scheme(db):
    return IdentifierScheme.objects.create(kind="case", code="ORDER", name="Order number")


@pytest.fixture
def identify(accessioner, case, system, order_scheme):  # noqa: F405
    """Record the number the external system gave the case."""

    def run(**changes):
        values = {
            "actor": accessioner,
            "case_id": case.pk,
            "system_id": system.pk,
            "scheme_id": order_scheme.pk,
            "value": ORDER,
            **changes,
        }
        return services.add_identifier(**values)

    return run
