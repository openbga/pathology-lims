"""Screening counts the same current cases as both of its dashboard links."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.days import laboratory_date
from cases.selectors import open_cases
from cases.tests.issued import cancel_case
from catalog.models import Priority
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.services import withdraw_block
from histology.tests.conftest import demonstration_patient as demonstration_patient
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, done, recut, reject
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import sign
from reports.tests.conftest import signer as signer
from reports.tests.test_cytology_release import ready as ready
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

from .screen_helpers import block, details, direct, screen
from .screen_helpers import checked_direct as checked_direct

pytestmark = pytest.mark.django_db
FIGURE = "nongyn_to_screen"
QUEUE = "cytology:screening"


def assert_parity(client, cases=(), *, ahead=(), demonstration=0):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    section, at_risk = response.context["sections"]
    assert at_risk["key"] == "at_risk"
    assert [item["key"] for item in at_risk["figures"]] == ["my_workload_missing_days"]
    assert section["key"] == "work" and section["clear"] is (not cases)
    assert [item["key"] for item in section["figures"]] == [FIGURE, "gynecology_to_screen"]
    figure = section["figures"][0]
    assert figure["key"] == FIGURE and figure["area"] == "screening"
    assert figure["count"] == len(cases)
    assert figure["ahead"] == len(ahead)
    assert figure["demonstration"] == demonstration
    assert figure["oldest_at"] == min((case.received_at for case in cases), default=None)
    assert f'href="{figure["url"]}"'.encode() in response.content
    if response.context["default_priority"]:
        assert f'href="{figure["ahead_url"]}"'.encode() in response.content
    for url, expected in ((figure["url"], cases), (figure["ahead_url"], ahead)):
        target = client.get(url)
        assert target.status_code == 200 and "no-store" in target["Cache-Control"]
        page = target.context["page_obj"]
        assert page.paginator.count == len(expected)
        assert [row["pk"] for row in page] == [case.pk for case in expected]
    return response


def test_receipt_priority_demonstration_and_blocked_work_are_counted_once(
    client,
    screener,
    cyto_case,
    cyto_parts,
    he,
    histotechnologist,
    accessioner,
    accession_args,
    nongyn,
    demonstration_patient,
):
    client.force_login(screener)
    assert_parity(client)
    older = cyto_case.received_at - timedelta(days=2)
    routine = accession_case(
        actor=accessioner,
        **accession_args(case_type=nongyn, collected_on=laboratory_date(older), received_at=older),
    )
    urgent = Priority.objects.create(code="FIRST", name="First", position=1)
    args = accession_args(case_type=nongyn, priority=urgent)
    demo = accession_case(
        actor=accessioner, **(args | {"patient": demonstration_patient, "demonstration": True})
    )
    same_time = accession_case(actor=accessioner, **args)
    # Blocked with no checks or part details, with both kinds on the demonstration case.
    part = demo.parts.get()
    cut(histotechnologist, demo, block(screener, part), count=2)
    direct(screener, part, he)
    block(screener, routine.parts.get())
    block(screener, same_time.parts.get())

    response = assert_parity(
        client, [demo, same_time, routine], ahead=[demo, same_time], demonstration=1
    )
    assert b"2 ahead of Routine" in response.content
    assert b"1 demonstration record" in response.content
    assert b"Oldest received" in response.content
    target = client.get(reverse(QUEUE))
    detail_url = reverse("cytology:case", args=[demo.pk])
    assert f'href="{detail_url}">{demo.number}</a> (demonstration)'.encode() in target.content

    # With no default, the same ahead filter returns zero.
    Priority.objects.filter(is_default=True).update(is_default=False)
    assert_parity(client, [demo, same_time, routine], demonstration=1)


def test_current_coverage_void_part_correction_move_and_cancel_change_both_links(
    client,
    screener,
    cyto_case,
    cyto_parts,
    checked_direct,
    accessioner,
    supervisor,
    other_patient,
):
    client.force_login(screener)
    assert_parity(client, [cyto_case])
    screen(screener, cyto_case, notes="Synthetic first screening.")
    assert_parity(client)
    screen(
        screener,
        cyto_case,
        action="correct",
        notes="Synthetic corrected screening.",
        reason="Clarified the wording.",
    )
    assert_parity(client)
    screen(screener, cyto_case, action="void", reason="Entered in error.")
    assert_parity(client, [cyto_case])
    screen(screener, cyto_case, reason="Fresh examination.")
    assert_parity(client)
    details(screener, cyto_parts[0], "Updated example detail.", reason="Checked the source.")
    assert_parity(client, [cyto_case])
    screen(screener, cyto_case, reason="Reviewed the current part details.")
    assert_parity(client)
    move(supervisor, cyto_case.pk, other_patient)
    assert_parity(client, [cyto_case])
    cancel_case(actor=accessioner, case_id=cyto_case.pk, reason="Example cancellation.")
    assert_parity(client)


def test_withdrawn_rejected_and_replacement_material_change_both_links(
    client,
    screener,
    cyto_case,
    cyto_parts,
    checked_direct,
    accessioner,
    histotechnologist,
    supervisor,
    reason,
):
    client.force_login(screener)
    screen(screener, cyto_case)
    assert_parity(client)
    cell = block(screener, cyto_parts[1])
    assert_parity(client, [cyto_case])
    withdraw_block(
        actor=supervisor,
        case_id=cyto_case.pk,
        block_id=cell.pk,
        expected_revision=cell.revision,
        reason="Recorded in error.",
    )
    assert_parity(client)
    reject(histotechnologist, cyto_case, checked_direct)
    assert_parity(client)
    replacement = recut(histotechnologist, cyto_case, checked_direct)
    assert_parity(client, [cyto_case])
    done(histotechnologist, cyto_case, replacement)
    assert_parity(client, [cyto_case])
    issue = raised(accessioner, cyto_case, reason, cyto_parts[0])
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert_parity(client)


def test_signed_out_case_stays_out_of_the_work_queue(
    client, screener, ready, signer, synthetic_pdf
):
    client.force_login(screener)
    assert open_cases(screener).filter(pk=ready.pk).exists()
    assert_parity(client)
    sign(signer, ready)
    assert not open_cases(screener).filter(pk=ready.pk).exists()
    assert_parity(client)


def test_dashboard_and_queue_query_counts_stay_fixed_for_forty_cases(
    client, screener, accessioner, accession_args, nongyn, he
):
    client.force_login(screener)

    def add_preparation():
        case = accession_case(actor=accessioner, **accession_args(case_type=nongyn))
        direct(screener, case.parts.get(), he)

    def read(route):
        with CaptureQueriesContext(connection) as captured:
            response = client.get(reverse(route))
        assert response.status_code == 200
        return response, [query["sql"] for query in captured.captured_queries]

    add_preparation()
    client.get(reverse("dashboard"))
    client.get(reverse(QUEUE))
    dashboard, dashboard_one = read("dashboard")
    queue, queue_one = read(QUEUE)
    assert (
        dashboard.context["figures"][0]["count"] == queue.context["page_obj"].paginator.count == 1
    )
    for _ in range(39):
        add_preparation()
    dashboard, dashboard_many = read("dashboard")
    queue, queue_many = read(QUEUE)
    assert len(dashboard_one) == len(dashboard_many)
    assert len(queue_one) == len(queue_many)
    assert (
        dashboard.context["figures"][0]["count"] == queue.context["page_obj"].paginator.count == 40
    )
    assert len(queue.context["page_obj"]) == 25
    (aggregate,) = [sql for sql in dashboard_many if "cytology_screen_pending" in sql]
    assert "COUNT(" in aggregate and "MIN(" in aggregate
    assert len([sql for sql in queue_many if "cytology_screen_pending" in sql]) == 2
