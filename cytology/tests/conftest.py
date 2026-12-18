"""Synthetic accessions through the ordinary case service."""

import pytest

from cases.tests.conftest import *  # noqa: F403 - shared accession fixtures
from catalog.models import CaseKind
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import (
    consultation_type as consultation_type,
)
from consultations.tests.conftest import (
    receiving_location as receiving_location,
)
from consultations.tests.conftest import (
    referring_lab as referring_lab,
)
from consultations.tests.conftest import (
    referring_pathologist as referring_pathologist,
)
from consultations.tests.conftest import (
    referring_site as referring_site,
)
from histology.tests.helpers import accession_case


@pytest.fixture
def route_args(request, accession_args):
    """Give each kind its actual prerequisites, even with a misleading code."""

    def build(*, case_type, **values):
        build_args = accession_args
        if case_type.kind == CaseKind.CONSULTATION:
            build_args = request.getfixturevalue("consultation_args")
        return build_args(case_type=case_type, **values)

    return build


@pytest.fixture
def screener(make_user):
    return make_user("screener", "cytotechnologist")


@pytest.fixture
def cyto_case(accessioner, accession_args, nongyn):
    args = accession_args(case_type=nongyn)
    first = args["parts"][0]
    args["parts"] = [{**first, "site_text": site} for site in ("Source one", "Source two")]
    return accession_case(actor=accessioner, **args)


@pytest.fixture
def cyto_parts(cyto_case):
    return list(cyto_case.parts.order_by("sequence"))
