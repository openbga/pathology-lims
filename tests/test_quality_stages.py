"""Time in each stage: one month's first signings by case type and by the pathologist who signed,
with the cases behind each count."""

from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cases.models import StageChange
from core import quality
from core.models import AccessRecord
from core.quality_views import _elapsed
from histology.checking import handoffs, mark_ready_again, send_back
from histology.models import Block
from histology.tests.conftest import he as he
from histology.tests.test_staining_services import cut, done
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from requisitions.tests.conftest import *  # noqa: F403 - synthetic case workflow fixtures
from requisitions.tests.helpers import gross
from signout.diagnosis import save_diagnosis
from signout.services import assign_case
from tests.test_quality_indicators import TICK, moment, records
from tests.test_quality_indicators import clock as clock
from tests.test_quality_indicators import laboratory as laboratory
from tests.test_quality_indicators import receive as receive
from tests.test_quality_indicators import review as review
from tests.test_quality_turnaround import biopsy as biopsy
from tests.test_quality_turnaround import colleague as colleague
from tests.test_quality_turnaround import target as target
from tests.test_quality_turnaround import working_week as working_week

pytestmark = pytest.mark.django_db
PAGE = reverse("quality-turnaround", args=["2024-03"])


@contextmanager
def at(when):
    """Stages reached inside are recorded at `when`."""
    with patch("cases.stages.timezone", SimpleNamespace(now=lambda: when)):
        yield


@pytest.fixture
def issue(receive, assistant, supervisor, signer, synthetic_pdf):
    """A case received at `start` whose parts are recorded, grossed and first signed the given
    hours later. `bench` does what comes between grossing and signing."""

    def make(start, recorded, grossed, signed, by=signer, blocks=(), bench=None, **options):
        def after(hours):
            return start + timedelta(hours=hours)

        with at(after(recorded)):
            case = receive(start, **options)
        part = case.parts.get()
        with at(after(grossed)):
            gross(assistant, part, blocks=blocks)
        if bench:
            bench(case, after)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=by.pk, seen=None)
        with patch("signout.diagnosis._database_clock", return_value=after(signed) - TICK):
            save_diagnosis(actor=by, case_id=case.pk, parts=[part.pk], text="Synthetic finding.")
        with patch("reports.services._database_clock", return_value=after(signed)):
            sign(by, case)
        return case

    return make


def breakdown(client, url=PAGE):
    response = client.get(url)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    return {
        table["key"]: {row["name"]: row for row in (*table["rows"], table["total"])}
        for table in response.context["stages"]
    }


def shown(row):
    return [cell["count"] for cell in row["cells"]], row["times"]


@pytest.mark.parametrize(
    "time,text",
    [
        (None, None),
        (timedelta(0), "0 min"),
        (timedelta(minutes=59, seconds=59), "59 min"),
        (timedelta(hours=5, minutes=20), "5 h 20 min"),
        (timedelta(days=2), "2 d 0 h"),
        (timedelta(days=31, hours=23, minutes=59), "31 d 23 h"),
    ],
)
def test_a_time_reads_to_the_unit_that_matters(time, text):
    assert _elapsed(time) == text


def test_each_row_shows_the_time_in_each_stage_and_a_second_visit_counts_there(
    review, issue, target, colleague, biopsy, histotechnologist, signer, he
):
    def there_and_back(case, after):
        block = Block.objects.get(part__case=case)
        with at(after(12)):
            done(histotechnologist, case, *cut(histotechnologist, case, block))
        with at(after(15)):  # 3 hours in review
            sent = send_back(
                actor=signer, case_id=case.pk, reason="Check.", seen_handoffs=handoffs(case.pk)
            )
        with at(after(55)):  # 40 more hours in histology, then 5 in review
            mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=sent.pk)

    start = moment(3, 1, 8)
    returned = issue(start, 2, 6, 60, blocks=["Bisected"], bench=there_and_back)
    # No block, so these two never enter histology.
    mine = issue(moment(3, 4, 8), 1, 4, 9, case_type=biopsy)
    theirs = issue(moment(3, 5, 8), 3, 8, 15, by=colleague, case_type=biopsy)
    issue(moment(3, 29, 8), 1, 2, 24 * 4)  # signed in April
    target(returned)

    surgical = f"{returned.case_type.code} · {returned.case_type.name}"
    everything = ([3, 0], ["2 h 0 min", "4 h 0 min", "1 d 22 h", "7 h 0 min"])
    expected = {
        "stages-case_type": {
            surgical: ([1, 0], ["2 h 0 min", "4 h 0 min", "1 d 22 h", "8 h 0 min"], [returned]),
            "BX · Small biopsy": (
                [2, 0],
                ["2 h 0 min", "4 h 0 min", None, "6 h 0 min"],
                [mine, theirs],
            ),
            "All": (*everything, [returned, mine, theirs]),
        },
        "stages-pathologist": {
            "signer": (
                [2, 0],
                ["1 h 30 min", "3 h 30 min", "1 d 22 h", "6 h 30 min"],
                [returned, mine],
            ),
            "Avery Example (colleague)": (
                [1, 0],
                ["3 h 0 min", "5 h 0 min", None, "7 h 0 min"],
                [theirs],
            ),
            "All": (*everything, [returned, mine, theirs]),
        },
    }
    found = breakdown(review)
    for key, rows in expected.items():
        assert set(found[key]) == set(rows)
        for name, (counts, times, cases) in rows.items():
            assert shown(found[key][name]) == (counts, times), name
            listed = records(review, found[key][name]["cells"][0], len(cases))
            assert {row["case_pk"] for row in listed} == {case.pk for case in cases}
            records(review, found[key][name]["cells"][1], 0)

    page = review.get(found["stages-case_type"][surgical]["cells"][0]["url"])
    (row,) = page.context["page_obj"]
    assert row["times"] == ["2 h 0 min", "4 h 0 min", "1 d 22 h", "8 h 0 min"]
    assert f"Case type: {surgical}" in page.content.decode()
    assert page.context["return_url"] == f"{PAGE}#stages-case_type"
    page = review.get(found["stages-pathologist"]["All"]["cells"][0]["url"])
    assert page.context["return_url"] == f"{PAGE}#stages-case_type"
    assert page.context["return_label"] == "Turnaround by case type and pathologist"


def test_a_case_from_before_stage_times_is_counted_apart_and_leaves_the_medians_alone(
    review, issue, target
):
    timed = issue(moment(3, 4, 8), 1, 3, 6)
    with patch("cases.stages.start"):
        older = issue(moment(3, 1, 8), 1, 30, 90)
    target(timed)
    row = breakdown(review)["stages-case_type"]["All"]
    assert shown(row) == ([1, 1], ["1 h 0 min", "2 h 0 min", None, "3 h 0 min"])
    (listed,) = records(review, row["cells"][1], 1)
    assert listed["case_pk"] == older.pk and listed["times"] == [None] * 4


def test_a_clock_that_stepped_back_never_gives_a_negative_time(review, issue, target):
    target(issue(moment(3, 4, 8), 2, 1, 6))
    case_time = breakdown(review)["stages-case_type"]["All"]
    assert shown(case_time) == ([1, 0], ["2 h 0 min", "0 min", None, "5 h 0 min"])


def test_a_month_without_signings_and_the_month_to_date(review, issue, target, clock):
    case = issue(moment(4, 10, 8), 1, 2, 4)
    target(case)
    empty = review.get(PAGE)
    assert empty.content.count(b'vr-empty-title">No first reports signed') == 4
    link = breakdown(review, reverse("quality-turnaround", args=["2024-04"]))
    link = link["stages-case_type"]["All"]["cells"][0]
    issue(moment(4, 11, 8), 1, 2, 5)  # signed after the page was calculated at noon
    clock(moment(4, 11, 14))
    records(review, link, 1)


def test_the_stage_lists_refuse_other_roles_and_edited_links_and_show_no_patient(
    review, make_user, patient, issue, target, signer, supervisor
):
    case = issue(moment(3, 4, 8), 1, 2, 4, clinical_history="Private description.")
    target(case)
    link = breakdown(review)["stages-pathologist"]["signer"]["cells"][0]["url"]
    for changed in (
        link + "&days=10",
        link + "&targets=x",
        link + f"&case_type={case.case_type_id}",
        link.replace("/timed/", "/all/"),
        link.replace(f"pathologist={signer.pk}", f"pathologist={supervisor.pk}"),
    ):
        assert review.get(changed).status_code == 400
    reads = AccessRecord.objects.count()
    for url in (PAGE, link):
        page = review.get(url).content.decode()
        for text in (patient.number, patient.family_name, "Private description."):
            assert text not in page
    assert AccessRecord.objects.count() == reads
    for user in (signer, make_user("stages-bench", "histotechnologist")):
        review.force_login(user)
        assert review.get(link).status_code == 403


def test_one_statement_for_both_tables_and_constant_queries(review, supervisor, issue, target):
    target(issue(moment(3, 4, 8), 1, 2, 4))

    def costs():
        totals = []
        for url in (PAGE, breakdown(review)["stages-case_type"]["All"]["cells"][0]["url"]):
            with CaptureQueriesContext(connection) as queries:
                assert review.get(url).status_code == 200
            totals.append(len(queries))
        return totals

    one = costs()
    for _ in range(3):
        issue(moment(3, 5, 8), 1, 2, 4)
    assert costs() == one
    scope = quality.reading(supervisor, moment(4, 11, 12))
    with CaptureQueriesContext(connection) as queries:
        found = quality.stage_breakdown(scope, scope.months[1])
    assert len(queries) == 1
    assert found["case_type"][None] == found["pathologist"][None]
    assert (
        found["case_type"][None]["timed"]
        == 4
        == StageChange.objects.filter(previous__isnull=True).count()
    )
