"""Review round 1 (2026-12-10), A04: with the shipped starter priorities (STAT 10, RUSH 20, ASAP 25,
ROUTINE 30 as the default, from the staff dashboards' change), a STAT case comes before a Routine
one in the same stage on both lists. Adopted from the reviewer's proving test. Synthetic data
only."""

from datetime import timedelta

import pytest
from django.urls import reverse

from catalog.starter import PRIORITIES
from histology.tests.helpers import accession_case
from signout.services import take_case
from signout.tests.conftest import *  # noqa: F403 - include accession and assignment fixtures
from signout.tests.helpers import page_cases

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("route", ["worklist", "unassigned"])
def test_starter_stat_case_precedes_routine_in_the_same_stage(
    client, route, supervisor, accessioner, accession_args, routine, stat, received, pathologist
):
    # Read the shipped starter settings, so correcting them also corrects this fixture.
    for code, _name, position, _default in PRIORITIES:
        if code in ("ROUTINE", "STAT"):
            priority = routine if code == "ROUTINE" else stat
            priority.position = position
            priority.save(update_fields=["position"])
    routine_case = accession_case(actor=accessioner, **accession_args(priority=routine))
    urgent_case = accession_case(
        actor=accessioner,
        **accession_args(priority=stat, received_at=received + timedelta(minutes=1)),
    )
    filters = {}
    if route == "worklist":
        for case in (routine_case, urgent_case):
            take_case(actor=pathologist, case_id=case.pk, seen=None)
        filters["pathologist"] = pathologist.pk
    client.force_login(supervisor)
    result = client.get(reverse("signout:" + route), filters)
    assert page_cases(result) == [urgent_case.pk, routine_case.pk], [
        row["priority_name"] for row in result.context["page_obj"]
    ]
