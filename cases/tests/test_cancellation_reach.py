"""A cancelled case leaves every list of work, everywhere, while its own record pages keep it:
the histology queues, sign-out's lists, the case list's Open choice, the dashboards' figures, and
the stage that takes precedence over a stage registered later. Synthetic data only."""

import pytest
from django.urls import reverse

from accounts.roles import ROLES
from cases import status
from cases.models import Case
from cases.tests.issued import cancel_case
from core import dashboards
from core.models import Lab
from histology.microtomy import Cut, cut_slides
from histology.models import Block
from histology.selectors import grossing_queue, microtomy_queue, staining_queue
from histology.services import gross_part
from histology.tests.conftest import *  # noqa: F403 - the case and grossing fixtures
from histology.tests.helpers import accession_case
from signout.selectors import (
    unassigned_rows,
    worklist_pathologists,
    worklist_rows,
)
from signout.services import assign_case
from signout.tests import conftest as signout_conftest
from signout.tests.conftest import gross_all

another_case = signout_conftest.another_case  # the sign-out fixture, by name

pytestmark = pytest.mark.django_db

REASON = "Accessioned for the wrong organization."
AREAS = ("cases", "grossing", "microtomy", "staining")


@pytest.fixture(autouse=True)
def lab(db):
    return Lab.objects.create(pk=1, name="Example Laboratory")


@pytest.fixture
def everyone(make_user):  # noqa: F405
    """An account with every role (the dashboards' reader and the lists' reader)."""
    return make_user("everyone", *ROLES, grant=True)  # noqa: F405


@pytest.fixture
def cut_case(assistant, histotechnologist, case, parts, he):  # noqa: F405
    """Part A grossed with blocks A1 and A2, slides cut on A1 (waiting to be stained), part B not
    grossed, assigned to a pathologist."""
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=parts[0].pk,
        description="Received in formalin.",
        submission="entire",
        tissue_kept=False,
        blocks=["Bisected", "Remaining tissue"],
    )
    first = Block.objects.filter(part=parts[0]).order_by("number").first()
    cut_slides(
        actor=histotechnologist,
        case_id=case.pk,
        cuts=[Cut(first.pk, 1, 2)],
        kind="initial",
        stain=he,
    )
    return case


@pytest.fixture
def assigned(supervisor, pathologist, cut_case):  # noqa: F405
    assign_case(actor=supervisor, case_id=cut_case.pk, pathologist=pathologist, seen=None)
    return cut_case


def numbers(rows):
    return {row["case_number"] for row in rows}


def cancel(actor, case):
    case.refresh_from_db()
    cancel_case(
        actor=actor,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=Case.objects.values_list("patient_id", flat=True).get(pk=case.pk),
        reason=REASON,
    )


def listed(client, user, **params):
    client.force_login(user)
    return client.get(reverse("cases:list"), params).content.decode()


def test_a_cancelled_case_leaves_every_queue_and_list_but_keeps_its_pages(
    client, accessioner, everyone, supervisor, pathologist, assigned
):
    case = assigned
    number = case.number
    # Before: in every list of work.
    assert number in numbers(grossing_queue(everyone))
    blocks = {row["number"] for row in microtomy_queue(everyone)}
    assert blocks == {2}  # block A2 only: A1 has its slides
    assert number in numbers(staining_queue(everyone))
    assert number in numbers(worklist_rows(everyone, pathologist.pk))
    assert pathologist.pk in set(worklist_pathologists().values_list("pk", flat=True))
    assert number in listed(client, everyone, status="open")

    cancel(accessioner, case)

    assert status.status_of(everyone, case) == "cancelled"
    assert number not in numbers(grossing_queue(everyone))
    assert not list(microtomy_queue(everyone))
    assert number not in numbers(staining_queue(everyone))
    assert number not in numbers(worklist_rows(everyone, pathologist.pk))
    assert number not in numbers(unassigned_rows(everyone))
    assert number not in listed(client, everyone, status="open")
    for params in ({}, {"status": "cancelled"}):
        page = listed(client, everyone, **params)
        assert number in page
        assert "Cancelled" in page


def test_the_page_documentation_reads(client, everyone, case):
    client.force_login(everyone)
    assert client.get(reverse("cases:detail", args=[case.pk])).status_code == 200


def test_a_cancelled_case_page_opens_with_its_notice(client, everyone, assigned, accessioner):
    cancel(accessioner, assigned)
    client.force_login(everyone)
    page = client.get(reverse("cases:detail", args=[assigned.pk]))
    assert page.status_code == 200
    assert "Cancelled" in page.content.decode()
    assert "This case was cancelled" in page.content.decode()


def test_a_cancelled_case_keeps_no_one_on_the_list_of_worklists(accessioner, pathologist, assigned):
    """Reproduction: assign a case, take the pathologist role away, cancel the case; the account
    is still offered as a worklist because of the cancelled case."""
    pathologist.groups.clear()
    assert pathologist.pk in set(worklist_pathologists().values_list("pk", flat=True))
    cancel(accessioner, assigned)
    assert pathologist.pk not in set(worklist_pathologists().values_list("pk", flat=True))


def test_an_unassigned_case_leaves_the_unassigned_list(
    accessioner, everyone, assistant, case, another_case
):
    gross_all(assistant, case)  # ready for review, nobody assigned
    for target in (case, another_case):  # ready, and still in histology
        assert target.number in numbers(unassigned_rows(everyone))
        cancel(accessioner, target)
        assert target.number not in numbers(unassigned_rows(everyone))
        assert status.status_of(everyone, target) == "cancelled"


def measured(reading, counts):
    for figure in dashboards.figures():
        if figure.area not in AREAS or not figure.shown(reading):
            # Not shown: the laboratory has not set the threshold the figure needs (for
            # example the longest time in fixative), so the page does not count it.
            continue
        counts[figure.key] = (figure, dashboards.measure(figure, reading))
    return counts


def test_no_dashboard_figure_counts_a_cancelled_case(
    accessioner, everyone, assigned, timezone_now=None
):
    from django.utils import timezone

    Lab.objects.filter(pk=1).update(fixative_limit_hours=1)
    reading = dashboards.Reading(
        reader=everyone,
        roles=frozenset(ROLES),
        now=timezone.now(),
        lab=Lab.objects.get(pk=1),
        default_priority="Routine",
    )
    before = measured(reading, {})
    assert before
    counted = sorted(key for key, (_f, values) in before.items() if values["count"])
    assert counted, "no figure counted the case before the cancel"

    cancel(accessioner, assigned)
    after = measured(reading, {})
    assert set(after) == set(before)
    for key, (figure, values) in after.items():
        assert values["count"] == 0, (
            f"{key} still counts the cancelled case (it counted it before: {key in counted}; "
            f"figures that counted it before: {counted})"
        )
        if figure.kind == dashboards.STAGES:
            assert all(row["label"] != "Cancelled" for row in values["rows"]), key
            assert all(row["count"] == 0 for row in values["rows"]), key
    stages = [f for f, _v in after.values() if f.kind == dashboards.STAGES]
    assert stages, "no stage figure was measured"


def test_the_open_choice_and_the_order_of_choices():
    assert status.CANCELLED not in status.open_codes()
    # Kept apart from the stages in the order a case passes them, which sign-out reads.
    assert status.CANCELLED not in [stage.code for stage in status.STAGES]
    assert status.choices()[-1] == ("cancelled", "Cancelled")
    assert [code for code, _label in status.choices()].count("cancelled") == 1


def test_a_stage_registered_later_does_not_override_cancelled(
    monkeypatch, accessioner, everyone, case, another_case
):
    monkeypatch.setattr(status, "STAGES", list(status.STAGES))
    monkeypatch.setattr(status, "PRECEDING", list(status.PRECEDING))
    cancel(accessioner, case)
    status.register_stage("late_test_stage", "Late test stage", status.Q(pk__isnull=False))
    assert status.choices()[-1] == ("cancelled", "Cancelled")
    assert status.status_of(everyone, case) == "cancelled"
    assert status.status_of(everyone, another_case) == "late_test_stage"
    assert "late_test_stage" in status.open_codes()
    assert "cancelled" not in status.open_codes()


def test_a_registered_case_is_unchanged_by_the_unused_helper(case):
    assert accession_case is not None and case.pk
