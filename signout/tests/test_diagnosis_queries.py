"""The review page keeps a query budget as a case grows: the same number of queries for one part
as for ten parts with drafts. Synthetic data only."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from histology.tests.helpers import accession_case
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403
from signout.tests.conftest import gross_all
from signout.tests.diagnosis_helpers import *  # noqa: F403
from signout.tests.diagnosis_helpers import draft

pytestmark = pytest.mark.django_db

PART_COUNT = 10
SLACK = 3


def queries(client, url):
    client.get(url)  # warm up: sessions, content types, caches
    with CaptureQueriesContext(connection) as captured:
        response = client.get(url)
    assert response.status_code == 200
    return len(captured), response


@pytest.fixture
def big_case(accessioner, assistant, supervisor, pathologist, accession_args, punch, formalin):
    """A case of ten grossed parts, assigned to `pathologist`, each of five drafts covering two
    parts."""
    case = accession_case(
        actor=accessioner,
        **accession_args(
            parts=[
                {"site_text": f"Skin, site {index}", "procedure": punch, "fixative": formalin}
                for index in range(PART_COUNT)
            ],
        ),
    )
    gross_all(assistant, case)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    ids = list(case.parts.order_by("sequence").values_list("pk", flat=True))
    for index in range(0, PART_COUNT, 2):
        draft(
            pathologist,
            case,
            ids[index : index + 2],
            f"Diagnosis {index}",
            microscopic="Micro",
            comment="Comment",
        )
    return case


@pytest.mark.parametrize("role", ["pathologist", "supervisor", "billing"])
def test_the_review_page_query_count_does_not_grow_with_parts_and_drafts(
    client, make_user, pathologist, mine, ids, big_case, role
):
    draft(pathologist, mine, ids[:1], "One part, one draft.")
    actor = pathologist if role == "pathologist" else make_user(f"q-{role}", role)
    client.force_login(actor)
    small, _ = queries(client, reverse("signout:case", args=[mine.pk]))
    large, response = queries(client, reverse("signout:case", args=[big_case.pk]))
    assert large <= small + SLACK, (small, large)
    # A fixed ceiling as well. The second review panel added four reads that don't grow with the
    # case (its requests, their open count for the sign-out, and two role checks).
    assert large <= 64
    if role != "billing":
        assert "Diagnosis 8" in response.content.decode()


@pytest.mark.parametrize("name", ["signout:preview", "signout:diagnosis-new"])
def test_the_other_pages_keep_a_budget_too(client, pathologist, mine, ids, big_case, name):
    draft(pathologist, mine, ids[:1], "One part, one draft.")
    client.force_login(pathologist)
    small, _ = queries(client, reverse(name, args=[mine.pk]))
    large, _ = queries(client, reverse(name, args=[big_case.pk]))
    assert large <= small + SLACK, (small, large)
