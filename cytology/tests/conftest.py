"""Synthetic accessions through the ordinary case service."""

import pytest

from cases.tests.conftest import *  # noqa: F403 - shared accession fixtures
from histology.tests.helpers import accession_case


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
