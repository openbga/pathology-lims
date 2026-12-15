"""Synthetic consultation return submissions, through the staff review selectors."""

import pytest
from django.db import connection
from django.utils import timezone

from cases.days import laboratory_date
from cases.services import accession_case
from cases.tests.issued import cancel_case
from consultations import return_selectors as selectors
from custody.tests.helpers import location
from referrals.directory import create_laboratory

from .arrivals import item


@pytest.fixture
def outside(supervisor):
    return location(supervisor, "OTHER", "external")


@pytest.fixture
def referral(supervisor, outside):
    laboratory = create_laboratory(
        actor=supervisor,
        code="OUT",
        name="Example receiving laboratory",
        address="Example road, Example region",
        location_revision_id=outside.revisions.get().pk,
    )
    return laboratory.revisions.get()


@pytest.fixture
def mixed(consultation_args, accessioner):
    return accession_case(
        actor=accessioner,
        **consultation_args(
            items=[item("a", "block"), item("b", parent_key="a"), item("c", "tissue", 2)],
            parts=[{}, {}],
        ),
    )


def cancel(user, case):
    cancel_case(actor=user, case_id=case.pk, reason="Synthetic duplicate order.")


def submit(user, case, outside, *lines):
    page = selectors.options(user, case.pk)
    selection = {
        "line_ids": [line.pk for line in (lines or page.actionable)],
        "location_revision_id": outside.revisions.get(revision=outside.revision).pk,
    }
    review = selectors.review(user, case.pk, token=page.token, **selection)
    return {
        **selection,
        "actor": user,
        "case_id": case.pk,
        "token": review.token,
        "confirmed": True,
        "returned_on": laboratory_date(timezone.now()),
        "carrier": "Example courier",
    }


def commit_checks():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")
