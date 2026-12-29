"""The list of clinical cases that are ready to sign, and the dashboard figure that counts it.
Synthetic data only."""

import re
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.days import laboratory_date
from cases.models import Case
from cases.services import accession_case
from cases.status import status_of
from cases.tests import issued
from catalog.models import Priority
from catalog.turnaround import create_target, save_calendar
from clinical.tests.test_orders import cancel, place
from clinical.tests.test_results import record
from histology.status import READY_FOR_REVIEW
from reports.dashboard import CLINICAL_TO_SIGN
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.clinical_cases import *  # noqa: F403 - a clinical case and its results
from reports.tests.clinical_cases import WHY, cancel_with_result, review
from reports.tests.conftest import grant_sign_out, sign
from reports.tests.test_amendment_queues import figure
from reports.tests.test_delivery_pages import assert_private, html, noted, url
from reports.tests.test_delivery_queue import listed
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db


@pytest.fixture
def ready_list(client, signer, viewer_signer):
    """The list and the figure agree on these cases, in order, for each pathologist who can sign."""

    def check(*expected):
        for reader in (signer, viewer_signer):
            client.force_login(reader)
            item = figure(client, CLINICAL_TO_SIGN)
            rows = list(listed(client, item["url"]))
            assert [row["number"] for row in rows] == [case.number for case in expected]
            assert item["count"] == len(expected)
            assert item["oldest_at"] == min((row["received"] for row in rows), default=None)
            for case in expected:
                assert status_of(reader, case) == READY_FOR_REVIEW
        return rows

    return check


@pytest.fixture
def finished(accessioner, recorder, reviewer, clinical_args, protein, lab):
    """Accession a one-specimen clinical case and review its only result."""

    def make(**changes):
        args = clinical_args(**changes)
        args["parts"] = args["parts"][:1]
        case = Case.objects.get(pk=accession_case(actor=accessioner, **args).pk)
        (order,) = place(accessioner, case.parts.get(), protein)
        record(recorder, order, "Trace")
        review(reviewer, order)
        return case

    return make


# --- When a case is listed ------------------------------------------------------------------------


def test_a_case_is_listed_from_its_last_review_until_it_is_signed(
    ready_list, accessioner, recorder, reviewer, signer, case, parts, count, protein, lab,
    synthetic_pdf,
):  # fmt: skip
    (first,) = place(accessioner, parts[0], count)
    record(recorder, first, Decimal(1), "None", "")
    review(reviewer, first)
    ready_list()  # specimen B has no test yet
    (second,) = place(accessioner, parts[1], protein)
    record(recorder, second, "Trace")
    ready_list()
    review(reviewer, second)
    ready_list(case)
    # A corrected result waits for a review of its own.
    record(recorder, second, "Negative", expected=1, why=WHY)
    ready_list()
    review(reviewer, second, result=2)
    ready_list(case)
    # So does a new order, until it is cancelled.
    (third,) = place(accessioner, parts[0], protein)
    ready_list()
    cancel(accessioner, third)
    ready_list(case)
    sign(signer, case)
    ready_list()


def test_cancelling_the_one_order_that_waits_lists_the_case(
    ready_list, accessioner, recorder, reviewer, case, ordered
):
    record(recorder, ordered[0], Decimal(1), "None", "")
    review(reviewer, ordered[0])
    ready_list()
    cancel(accessioner, ordered[1])
    ready_list(case)
    # With no test left there is nothing to report.
    cancel_with_result(accessioner, ordered[0])
    ready_list()


def test_a_hold_marks_the_case_and_a_rejection_that_leaves_no_test_removes_it(
    ready_list, client, accessioner, supervisor, case, ready, parts, reason
):
    (row,) = ready_list(case)
    assert not row["held"] and "On hold</span>" not in html(client.get(url("clinical_to_sign")))
    issue = raised(accessioner, case, reason, part=parts[1], specimen_failure=True)
    (row,) = ready_list(case)
    assert row["held"] and "On hold</span>" in html(client.get(url("clinical_to_sign")))
    decided(supervisor, issue, "reject", reviewed_material=True)
    (row,) = ready_list(case)
    assert not row["held"]
    cancel_with_result(accessioner, parts[0].clinical_orders.get())
    ready_list()


def test_rejecting_the_last_specimen_with_a_test_removes_the_case(
    ready_list, accessioner, supervisor, recorder, reviewer, case, ordered, parts, reason
):
    record(recorder, ordered[0], Decimal(1), "None", "")
    review(reviewer, ordered[0])
    cancel(accessioner, ordered[1])
    ready_list(case)
    issue = raised(accessioner, case, reason, part=parts[0], specimen_failure=True)
    decided(supervisor, issue, "reject", reviewed_material=True)
    ready_list()


def test_a_cancelled_case_leaves_the_list(ready_list, supervisor, case, ready):
    ready_list(case)
    issued.cancel_case(actor=supervisor, case_id=case.pk, reason=WHY)
    ready_list()


def test_only_clinical_cases_are_listed_and_in_no_other_list(
    ready_list, client, signer, case, ready, slide_case
):
    surgical, _slide = slide_case
    assert status_of(signer, surgical) == READY_FOR_REVIEW
    ready_list(case)
    client.force_login(signer)
    for name in ("worklist", "unassigned"):
        shown = [row["case_number"] for row in listed(client, reverse(f"signout:{name}"))]
        assert shown == ([surgical.number] if name == "worklist" else [])


# --- Order, dates and filters ---------------------------------------------------------------------


def test_the_highest_priority_then_the_oldest_receipt_is_first(
    ready_list, client, finished, routine
):
    now = timezone.now()
    urgent = Priority.objects.create(code="URGENT", name="Urgent", position=routine.position - 1)
    collected = laboratory_date(now) - timedelta(days=2)
    newer = finished(received_at=now - timedelta(hours=1), collected_on=collected)
    older = finished(received_at=now - timedelta(hours=9), collected_on=collected)
    first = finished(received_at=now - timedelta(hours=2), collected_on=collected, priority=urgent)
    rows = ready_list(first, older, newer)
    base = url("clinical_to_sign")
    assert rows[0]["priority_name"] == "Urgent"
    assert [row["number"] for row in listed(client, base + "?ahead=yes")] == [first.number]
    assert [row["number"] for row in listed(client, base + "?sort=received")] == [
        older.number,
        first.number,
        newer.number,
    ]
    assert [row["number"] for row in listed(client, base + "?sort=-number")] == [
        first.number,
        older.number,
        newer.number,
    ]
    assert [row["number"] for row in listed(client, base + "?q=" + newer.number)] == [newer.number]
    assert not listed(client, base + "?ahead=wrong")


def test_the_due_date_follows_the_turnaround_target(
    ready_list, client, supervisor, finished, clinical, routine
):
    case = finished()
    (row,) = ready_list(case)
    assert row["due"] is None
    save_calendar(
        actor=supervisor,
        expected_revision=0,
        reason="",
        weekdays=["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],
        holidays=[],
    )
    create_target(
        actor=supervisor,
        case_type=clinical,
        priority=routine,
        working_days=3,
        starts_from="received",
    )
    (row,) = ready_list(case)
    due = laboratory_date(case.received_at) + timedelta(days=3)
    assert row["due"].on == due
    assert f'<time datetime="{due}">{due}</time>' in html(client.get(url("clinical_to_sign")))


# --- Who reads it, and what it shows --------------------------------------------------------------


def test_only_pathologists_who_can_sign_out_read_the_list(
    client, signer, viewer_signer, recorder, reviewer, supervisor, make_user, clinic, case, ready
):
    route = url("clinical_to_sign")
    assert client.get(route).status_code == 302
    pathologist = make_user("reader", "pathologist")
    admin = grant_sign_out(make_user("power", "admin", is_superuser=True))
    portal = make_user("portal", "supervisor", client=clinic)
    for user in (portal, recorder, reviewer, supervisor, admin, pathologist, signer, viewer_signer):
        client.force_login(user)
        allowed = user in (signer, viewer_signer)
        response = client.get(route)
        assert response.status_code == (200 if allowed else 403), user
        assert not noted(response).exists()
        assert client.post(route).status_code in ((405,) if allowed else (403, 405))
        if user in (admin, pathologist, signer):
            assert (route in html(client.get(reverse("signout:worklist")))) == allowed
            board = client.get(reverse("dashboard"), {"role": "pathologist"})
            shown = {item["key"] for item in board.context["figures"]}
            assert (CLINICAL_TO_SIGN.key in shown) == allowed
            assert not any(row["key"] == CLINICAL_TO_SIGN.key for row in board.context["absent"])
    signer.user_permissions.clear()
    client.force_login(signer)
    assert client.get(route).status_code == 403


def test_the_row_opens_the_case_and_shows_no_result_and_no_patient(
    client, signer, case, patient, ready
):
    client.force_login(signer)
    with CaptureQueriesContext(connection) as queries:
        assert figure(client, CLINICAL_TO_SIGN)["count"] == 1
        response = client.get(url("clinical_to_sign"))
    for query in queries:
        assert "clinical_clinicalresultvalue" not in query["sql"]
        assert "patients_patient" not in query["sql"]
    for row in response.context["page_obj"]:
        assert set(row) == {
            "pk",
            "number",
            "status",
            "held",
            "type_name",
            "priority_name",
            "received",
            "demonstration",
            "due_type_id",
            "due_priority_id",
            "due_collected_on",
            "due",
        }
    assert_private(response)
    text = html(response)
    for hidden in ("Trace", "141.5", "Protein", patient.number):
        assert hidden not in text
    page = reverse("cases:detail", args=[case.pk])
    assert re.search(rf'<a class="vr-row-link" href="{re.escape(page)}">{case.number}</a>', text)
    # The case's page offers the signature.
    assert reverse("reports:sign", args=[case.pk]) in html(client.get(page))


# --- Many cases -----------------------------------------------------------------------------------


def test_the_dashboard_and_the_list_use_fixed_queries_for_one_or_forty_cases(
    client, signer, finished, routine
):
    urgent = Priority.objects.create(code="URGENT", name="Urgent", position=routine.position - 1)
    first = finished(priority=urgent, demonstration=True)
    client.force_login(signer)

    def measure(expected):
        figure(client, CLINICAL_TO_SIGN)
        with CaptureQueriesContext(connection) as board:
            item = figure(client, CLINICAL_TO_SIGN)
        assert item["count"] == expected
        assert item["ahead"] == item["demonstration"] == 1
        with CaptureQueriesContext(connection) as rows:
            page = listed(client, item["url"])
        assert page.paginator.count == expected and len(page) == min(25, expected)
        assert page[0]["number"] == first.number and page[0]["demonstration"]
        assert [row["number"] for row in listed(client, item["ahead_url"])] == [first.number]
        return len(board), len(rows)

    one = measure(1)
    for _ in range(39):
        finished()
    assert measure(40) == one
    assert len(listed(client, url("clinical_to_sign") + "?page=2")) == 15
