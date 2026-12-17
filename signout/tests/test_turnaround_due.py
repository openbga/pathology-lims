"""Due dates on the pathologist's lists (cases.turnaround): the worklist's and the unassigned
list's Due filter and column, and the Overdue and Due today counts beside My cases ready for review
and My cases in histology, each opening the worklist with that Due filter. Synthetic data only."""

import datetime

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.days import laboratory_date, laboratory_zone
from catalog.models import Priority
from catalog.turnaround import create_target, save_calendar
from histology.tests.helpers import accession_case
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - accession and assignment fixtures
from signout.tests.conftest import gross_all

pytestmark = pytest.mark.django_db

EVERY_DAY = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def at_noon(days_ago):
    day = laboratory_date(timezone.now()) - datetime.timedelta(days=days_ago)
    received = datetime.datetime.combine(day, datetime.time(12), tzinfo=laboratory_zone())
    return min(received, timezone.now() - datetime.timedelta(minutes=5))


def listed(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.context["page_obj"].paginator.count


@pytest.fixture
def urgent(db):
    return Priority.objects.create(code="URGENT", name="Urgent", position=1)


@pytest.fixture
def targets(supervisor, surgical, routine, urgent):  # noqa: F405
    """A seven-day week; routine surgical cases 1 working day from receipt, urgent ones 3."""
    save_calendar(actor=supervisor, expected_revision=0, reason="", weekdays=EVERY_DAY, holidays=[])
    for priority, days in ((routine, 1), (urgent, 3)):
        create_target(
            actor=supervisor,
            case_type=surgical,
            priority=priority,
            working_days=days,
            starts_from="received",
        )


@pytest.fixture
def make(accessioner, accession_args, punch, formalin, assistant, supervisor):  # noqa: F405
    def build(days_ago, *, ready, whose=None, **changes):
        received = at_noon(days_ago)
        case = accession_case(
            actor=accessioner,
            **accession_args(
                received_at=received,
                collected_on=laboratory_date(received),
                parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}],
                **changes,
            ),
        )
        if ready:
            gross_all(assistant, case)
        if whose is not None:
            assign_case(actor=supervisor, case_id=case.pk, pathologist=whose.pk, seen=None)
        return case

    return build


@pytest.fixture
def mine(targets, make, pathologist, pathologist_two, urgent):  # noqa: F405
    return {
        "ready_overdue": make(3, ready=True, whose=pathologist),
        "ready_today": make(3, ready=True, whose=pathologist, priority=urgent),
        "ready_later": make(0, ready=True, whose=pathologist),
        "histology_today": make(1, ready=False, whose=pathologist),
        "histology_today_urgent": make(3, ready=False, whose=pathologist, priority=urgent),
        "colleague_overdue": make(4, ready=True, whose=pathologist_two),
        "nobody_overdue": make(5, ready=True),
    }


def my_figures(client, pathologist):
    client.force_login(pathologist)
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    shown = {figure["key"]: figure for figure in response.context["figures"]}
    return shown["my_ready_for_review"], shown["my_in_histology"], response.content.decode()


def test_my_figures_count_overdue_and_due_today_as_the_worklist_filter_does(
    client, pathologist, mine
):
    ready, histology, body = my_figures(client, pathologist)
    assert {due["state"]: due["count"] for due in ready["due"]} == {"overdue": 1, "today": 1}
    assert {due["state"]: due["count"] for due in histology["due"]} == {"overdue": 0, "today": 2}
    for figure in (ready, histology):
        for due in figure["due"]:
            assert listed(client, due["url"]) == due["count"], (figure["key"], due["state"])
            assert f'href="{due["url"].replace("&", "&amp;")}"' in body
    worklist = client.get(reverse("signout:worklist"), {"due": "overdue"}).context["page_obj"]
    assert [row["case_pk"] for row in worklist] == [mine["ready_overdue"].pk]
    assert worklist[0]["due"].label == "Overdue 2 d"


def test_the_due_column_and_filter_on_the_unassigned_list(client, pathologist, mine):
    client.force_login(pathologist)
    response = client.get(reverse("signout:unassigned"), {"due": "overdue"})
    rows = list(response.context["page_obj"])
    assert [row["case_pk"] for row in rows] == [mine["nobody_overdue"].pk]
    assert "Overdue 4 d" in response.content.decode()
    assert listed(client, reverse("signout:unassigned") + "?due=today") == 0


def test_no_due_counts_while_no_target_is_active(client, pathologist, make):
    make(3, ready=True, whose=pathologist)
    ready, histology, body = my_figures(client, pathologist)
    assert ready["due"] is None and histology["due"] is None
    assert "vr-queue-due" not in body


@pytest.mark.parametrize("role", ["pathologist", "supervisor"])
def test_a_page_with_due_counts_runs_as_many_queries_for_one_case_as_for_forty(
    client, targets, make, pathologist, supervisor, role
):
    client.force_login(pathologist if role == "pathologist" else supervisor)

    def queries():
        client.get(reverse("dashboard"))
        with CaptureQueriesContext(connection) as captured:
            assert client.get(reverse("dashboard")).status_code == 200
        return len(captured.captured_queries)

    make(2, ready=True, whose=pathologist)
    one = queries()
    for index in range(39):
        make(index % 5, ready=bool(index % 2), whose=pathologist if index % 3 else None)
    assert queries() == one
