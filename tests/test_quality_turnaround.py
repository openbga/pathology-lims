"""Turnaround within target: first signings judged against the laboratory's working-day targets,
by month, with the cases behind each count and the supervisor's dashboard figure."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db import connection
from django.db.models import DateField, Value
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.turnaround import Turnaround, WorkingDaysThrough
from catalog.models import CaseType, Priority
from catalog.turnaround import create_target, save_calendar, update_target
from core import quality
from core.dashboards import share
from core.models import AccessRecord, Lab
from histology.tests.test_rejected_slides import seal
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import grant_sign_out
from requisitions.tests.conftest import *  # noqa: F403 - synthetic case workflow fixtures
from tests.test_quality_indicators import DASHBOARD, PAGE, moment, records, tables
from tests.test_quality_indicators import clock as clock
from tests.test_quality_indicators import issue_report as issue_report
from tests.test_quality_indicators import laboratory as laboratory
from tests.test_quality_indicators import receive as receive
from tests.test_quality_indicators import review as review

pytestmark = pytest.mark.django_db
WEEK = ["monday", "tuesday", "wednesday", "thursday", "friday"]
KEY = "turnaround_within_target"
REASON = "Synthetic turnaround"


@pytest.fixture
def working_week(supervisor):
    def save(holidays=(), revision=0):
        return save_calendar(
            actor=supervisor,
            expected_revision=revision,
            reason=REASON,
            weekdays=WEEK,
            holidays=list(holidays),
        )

    save()
    return save


@pytest.fixture
def target(supervisor, working_week):
    def make(case, days=2, starts_from="received"):
        return create_target(
            actor=supervisor,
            case_type=case.case_type,
            priority=case.priority,
            working_days=days,
            starts_from=starts_from,
            reason=REASON,
        )

    return make


def series(client):
    return tables(client)["turnaround"]


def figure(client):
    response = client.get(DASHBOARD, {"role": "supervisor"})
    shown = {row["key"]: row for row in response.context["figures"]}
    return shown.get(KEY), response


def counts(row):
    return [row[key]["count"] for key in ("all", "within", "outside", "untargeted")]


@pytest.mark.parametrize(
    "weekdays,holidays",
    [
        ((0, 1, 2, 3, 4), ()),
        ((0, 1, 2, 3, 4), (date(2024, 3, 29), date(2024, 4, 1))),
        ((6, 0, 1, 2, 3), (date(2024, 3, 27), date(2024, 3, 30))),
        ((2,), ()),
    ],
)
def test_the_query_agrees_with_the_due_date(lab, weekdays, holidays):
    """Signed on or before the due date exactly when fewer working days than the target lie
    between, for every start day of a week and signings up to three weeks later."""
    calendar = Turnaround(frozenset(weekdays), frozenset(holidays), {})
    pairs = [
        (start, start + timedelta(days=after))
        for start in (date(2024, 3, 20) + timedelta(days=n) for n in range(7))
        for after in range(-1, 22)
    ]
    days = sorted({day for start, end in pairs for day in (start, end - timedelta(days=1), end)})
    found = Lab.objects.annotate(
        **{
            f"day_{day:%Y%m%d}": WorkingDaysThrough(Value(day, DateField()), weekdays, holidays)
            for day in days
        }
    ).values()[0]
    through = {day: found[f"day_{day:%Y%m%d}"] for day in days}
    for start, end in pairs:
        elapsed = through[end - timedelta(days=1)] - through[start]
        if end > start:
            between = (start + timedelta(days=n + 1) for n in range((end - start).days))
            assert through[end] - through[start] == sum(map(calendar.is_working, between))
        for allowed in (1, 2, 5):
            assert (elapsed < allowed) == (end <= calendar.add(start, allowed)), (start, end)


def test_the_dashboard_rounds_a_share_as_quality_indicators_does():
    assert share(1, 16) == f"{quality.per_hundred(1, 16)}%" == "6.3%"
    assert share(0, 0) is None and share(2, 2) == "100.0%"


def test_friday_receipt_is_within_two_days_on_tuesday_and_past_on_wednesday(
    review, issue_report, target
):
    friday = moment(3, 22, 9)
    # Late on Tuesday in the laboratory is already Wednesday in UTC.
    tuesday, _ = issue_report(friday, moment(3, 26, 23, 30))
    wednesday, _ = issue_report(friday, moment(3, 27, 0, 30))
    target(tuesday)
    with timezone.override("Asia/Tokyo"):
        current, march, february = series(review)[:3]
    assert counts(march) == [2, 1, 1, 0] and march["rate"] == Decimal("50.0")
    assert counts(current) == counts(february) == [0, 0, 0, 0]
    assert current["rate"] is None
    (within,) = records(review, march["within"], 1)
    (outside,) = records(review, march["outside"], 1)
    assert (within["case_pk"], outside["case_pk"]) == (tuesday.pk, wednesday.pk)
    assert within["due"] == outside["due"] == date(2024, 3, 26)
    page = review.get(march["within"]["url"]).content.decode()
    assert "2 working days from receipt" in page and "2024-03-26 23:30 EDT" in page
    records(review, march["all"], 2)
    records(review, march["untargeted"], 0)
    records(review, current["all"], 0)

    shown, response = figure(review)
    rate = shown["rate"]
    assert (rate["count"], rate["denominator"], rate["share"]) == (1, 2, "50.0%")
    assert (rate["period"], rate["previous_period"]) == ("Mar 2024", "Feb 2024")
    assert (rate["previous"], rate["previous_denominator"], rate["previous_share"]) == (0, 0, None)
    assert shown["url"] == march["within"]["url"]
    assert rate["previous_url"] == february["within"]["url"]
    assert tuesday.number not in response.content.decode()


def test_each_target_counts_from_its_own_start_and_cases_without_one_stand_apart(
    review, issue_report, target
):
    rush = Priority.objects.create(code="RUSH", name="Rush", position=1)
    routine, _ = issue_report(moment(3, 22), moment(3, 26))
    # Collected on Wednesday and received on Friday: two working days end on that Friday.
    collected, _ = issue_report(
        moment(3, 22), moment(3, 25), priority=rush, collected_on=date(2024, 3, 20)
    )
    target(collected, starts_from="collected")
    march = series(review)[1]
    assert counts(march) == [1, 0, 1, 1]
    (row,) = records(review, march["outside"], 1)
    assert (row["case_pk"], row["due"]) == (collected.pk, date(2024, 3, 22))
    assert row["working_days"] == 3  # Thursday, Friday and Monday, not Monday alone
    (row,) = records(review, march["untargeted"], 1)
    assert (row["case_pk"], row["due"], row["target"]) == (routine.pk, None, None)


def test_changed_targets_or_holidays_restate_the_months_and_retire_old_links(
    review, issue_report, target, supervisor, working_week
):
    case, _ = issue_report(moment(3, 22), moment(3, 27))
    row = target(case)
    old = series(review)[1]
    assert counts(old) == [1, 0, 1, 0]
    working_week([(date(2024, 3, 25), "Synthetic holiday")], revision=1)
    refused = review.get(old["outside"]["url"])
    assert refused.status_code == 409 and b"turnaround targets" in refused.content
    assert case.number not in refused.content.decode()
    march = series(review)[1]
    assert counts(march) == [1, 1, 0, 0]
    records(review, march["within"], 1)
    for url in (
        march["within"]["url"].split("?")[0],
        march["within"]["url"].replace("targets=", "targets=0"),
    ):
        assert review.get(url).status_code == 409
    for url in (
        march["within"]["url"] + "&days=10",
        march["within"]["url"].replace("/within/", "/delayed/"),
    ):
        assert review.get(url).status_code == 400

    update_target(
        actor=supervisor,
        target_id=row.pk,
        expected_revision=row.revision,
        reason="Retire the example.",
        working_days=row.working_days,
        starts_from=row.starts_from,
        is_active=False,
    )
    assert "turnaround" not in tables(review)
    assert review.get(march["within"]["url"]).status_code == 409
    shown, response = figure(review)
    assert shown is None and KEY in {item["key"] for item in response.context["absent"]}


def test_demonstration_cases_count_only_in_the_sealed_laboratory(
    review, lab, supervisor, issue_report, target, demonstration_patient
):
    case, _ = issue_report(moment(3, 22), moment(3, 26))
    issue_report(moment(3, 22), moment(3, 26), patient=demonstration_patient, demonstration=True)
    target(case)
    assert counts(series(review)[1]) == [1, 1, 0, 0]
    assert figure(review)[0]["count"] == 1
    seal(lab, supervisor)
    march = series(review)[1]
    assert sum(row["demonstration"] for row in records(review, march["within"], 2)) == 1
    shown = figure(review)[0]
    assert shown["count"] == 2
    assert shown["rate"]["denominator_label"] == "With a demonstration target"
    assert b"from receipt (demonstration value)" in review.get(march["within"]["url"]).content


def test_only_supervisors_read_the_figure_and_its_lists_without_patient_details(
    review, make_user, patient, issue_report, target, signer
):
    case, _ = issue_report(moment(3, 22), moment(3, 26), clinical_history="Private description.")
    target(case)
    link = series(review)[1]["within"]
    reads = AccessRecord.objects.count()
    page = review.get(link["url"])
    for text in (patient.number, patient.family_name, "Private description."):
        assert text not in page.content.decode()
    assert AccessRecord.objects.count() == reads
    review.force_login(make_user("turnaround-admin", "admin"))
    records(review, link, 1)
    for user in (signer, make_user("turnaround-bench", "histotechnologist")):
        review.force_login(user)
        for url in (PAGE, link["url"]):
            refused = review.get(url, headers={"HX-Request": "true"})
            assert refused.status_code == 403 and case.number not in refused.content.decode()


def test_one_statement_for_all_months_and_constant_queries(
    review, supervisor, issue_report, target
):
    case, _ = issue_report(moment(3, 22), moment(3, 26))
    target(case)
    figure(review)  # save the role choice before measuring

    def costs(count):
        totals = []
        for read in (
            lambda: figure(review),
            lambda: records(review, series(review)[1]["within"], count),
        ):
            with CaptureQueriesContext(connection) as queries:
                read()
            totals.append(len(queries))
        return totals

    one = costs(1)
    for _ in range(3):
        issue_report(moment(3, 22), moment(3, 26))
    assert costs(4) == one
    scope = quality.reading(supervisor, moment(4, 11, 12))
    with CaptureQueriesContext(connection) as queries:
        assert len(quality.turnaround_counts(scope)) == 13
    # A subquery for each case makes the planner compile the statement on every visit.
    assert len(queries) == 1 and "generate_series" not in queries[0]["sql"]


@pytest.fixture
def biopsy(lab):
    return CaseType.objects.create(code="BX", name="Small biopsy", kind="surgical", prefix="B")


@pytest.fixture
def colleague(make_user, fresh_limits):
    return grant_sign_out(
        make_user("colleague", "pathologist", first_name="Avery", last_name="Example")
    )


def breakdown(client, month="2024-03"):
    """{table: {row name: row}} of the month's page, its total under "All"."""
    response = client.get(reverse("quality-turnaround", args=[month]))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    return {
        table["key"]: {row["name"]: row for row in (*table["rows"], table["total"])}
        for table in response.context["tables"]
    }


def numbers(row):
    return [cell["count"] for cell in row["cells"]]


def test_the_breakdown_adds_up_to_the_month_and_each_count_opens_its_cases(
    review, issue_report, target, colleague, biopsy
):
    friday = moment(3, 22, 9)
    quick, first = issue_report(friday, moment(3, 25))  # 1 working day, within
    slow, _ = issue_report(friday, moment(3, 28), by=colleague)  # 4, past
    weekend, _ = issue_report(friday, moment(3, 30), by=colleague, case_type=biopsy)  # 5, past
    open_target, _ = issue_report(
        friday,
        moment(3, 26),
        case_type=biopsy,
        priority=Priority.objects.create(code="RUSH", name="Rush", position=1),
    )
    target(quick)
    target(weekend, days=5)
    # A later version signed the same month, whoever signs it, moves nothing.
    with patch("reports.services._database_clock", return_value=moment(3, 27)):
        addendum(colleague, quick, first)
    issue_report(friday, moment(4, 1))  # another month

    march = series(review)[1]
    assert counts(march) == [3, 1, 2, 1]
    assert march["breakdown_url"] == reverse("quality-turnaround", args=["2024-03"])
    found = breakdown(review)
    surgical = f"{quick.case_type.code} · {quick.case_type.name}"
    mine, theirs = "signer", "Avery Example (colleague)"
    expected = {
        "case_type": {
            surgical: ([2, 1, 1, 0], Decimal("50.0"), 2.5, [[quick, slow], [quick], [slow], []]),
            "BX · Small biopsy": (
                [1, 0, 1, 1],
                Decimal("0.0"),
                5,
                [[weekend], [], [weekend], [open_target]],
            ),
        },
        "pathologist": {
            mine: ([1, 1, 0, 1], Decimal("100.0"), 1, [[quick], [quick], [], [open_target]]),
            theirs: ([2, 0, 2, 0], Decimal("0.0"), 4.5, [[slow, weekend], [], [slow, weekend], []]),
        },
    }
    for by, rows in expected.items():
        total = found[by].pop("All")
        assert numbers(total) == counts(march) and total["rate"] == march["rate"]
        assert total["median_days"] == 4
        assert set(found[by]) == set(rows)
        assert [sum(n) for n in zip(*map(numbers, found[by].values()), strict=True)] == (
            numbers(total)
        )
        for name, (cohorts, rate, median, cases) in rows.items():
            row = found[by][name]
            assert (numbers(row), row["rate"], row["median_days"]) == (cohorts, rate, median)
            for cell, held in zip(row["cells"], cases, strict=True):
                listed = records(review, cell, len(held))
                assert {item["case_pk"] for item in listed} == {case.pk for case in held}
        for cell, link in zip(total["cells"], march["cells"], strict=True):
            assert cell["url"] == link["url"]

    page = review.get(found["pathologist"][theirs]["cells"][2]["url"])
    # Due Friday 29 March and signed that Saturday: 5 working days taken, and past.
    row = next(row for row in page.context["page_obj"] if row["case_pk"] == weekend.pk)
    assert (row["due"], row["working_days"]) == (date(2024, 3, 29), 5)
    assert f"Pathologist: {theirs}" in page.content.decode()
    assert page.context["return_url"].endswith("/2024-03/turnaround/#pathologist")


def test_a_row_without_a_target_has_no_share_or_median(review, issue_report, target, biopsy):
    case, _ = issue_report(moment(3, 22), moment(3, 26))
    target(case)
    issue_report(moment(3, 22), moment(3, 26), case_type=biopsy)
    found = breakdown(review)["case_type"]
    row = found["BX · Small biopsy"]
    assert numbers(row) == [0, 0, 0, 1] and row["rate"] is row["median_days"] is None
    assert numbers(found["All"]) == [1, 1, 0, 1] and found["All"]["median_days"] == 2


def test_the_month_to_date_and_the_months_beside_it(review, issue_report, target, clock):
    case, _ = issue_report(moment(4, 10), moment(4, 11, 11))
    target(case)
    row = breakdown(review, "2024-04")["case_type"]["All"]
    assert numbers(row) == [1, 1, 0, 0]
    issue_report(moment(4, 10), moment(4, 11, 12))
    clock(moment(4, 11, 13))
    records(review, row["cells"][0], 1)  # the link keeps its calculation instant
    assert numbers(breakdown(review, "2024-04")["case_type"]["All"]) == [2, 2, 0, 0]
    for month, earlier, later in (
        ("2024-04", "2024-03", None),
        ("2024-03", "2024-02", "2024-04"),
        ("2023-04", None, "2023-05"),
    ):
        context = review.get(reverse("quality-turnaround", args=[month])).context
        assert (context["earlier"], context["later"]) == (earlier, later)
    empty = review.get(reverse("quality-turnaround", args=["2024-02"]))
    assert empty.content.count(b'vr-empty-title">No first reports signed') == 4


def test_the_breakdown_refuses_other_roles_months_and_records(
    review, make_user, patient, issue_report, target, signer, supervisor, biopsy
):
    page = reverse("quality-turnaround", args=["2024-03"])
    assert review.get(page).status_code == 409  # no working days or target yet
    case, _ = issue_report(moment(3, 22), moment(3, 26), clinical_history="Private description.")
    target(case)
    for month in ("2023-03", "2024-05", "2024-3", "x"):
        assert review.get(reverse("quality-turnaround", args=[month])).status_code == 400
    link = breakdown(review)["pathologist"]["signer"]["cells"][0]["url"]
    for changed in (
        link + f"&case_type={case.case_type_id}",
        link.replace(f"pathologist={signer.pk}", f"pathologist={supervisor.pk}"),
        link.replace(f"pathologist={signer.pk}", f"case_type={biopsy.pk}"),
        link.replace(f"pathologist={signer.pk}", "pathologist=x"),
        link.replace(f"pathologist={signer.pk}", f"pathologist={2**63}"),
        link.replace("/turnaround/all/", "/slides/all/"),
    ):
        refused = review.get(changed)
        assert refused.status_code == 400, changed
        assert case.number not in refused.content.decode()
    reads = AccessRecord.objects.count()
    for url in (page, link):
        shown = review.get(url).content.decode()
        for text in (patient.number, patient.family_name, "Private description."):
            assert text not in shown
    assert AccessRecord.objects.count() == reads
    review.force_login(make_user("breakdown-admin", "admin"))
    assert review.get(page).status_code == 200
    for user in (signer, make_user("breakdown-bench", "histotechnologist")):
        review.force_login(user)
        for url in (page, link):
            assert review.get(url).status_code == 403
    review.logout()
    assert review.get(page).status_code == 302


def test_the_breakdown_leaves_out_demonstration_cases_until_the_laboratory_is_sealed(
    review, lab, supervisor, issue_report, target, demonstration_patient
):
    case, _ = issue_report(moment(3, 22), moment(3, 26))
    issue_report(moment(3, 22), moment(3, 26), patient=demonstration_patient, demonstration=True)
    target(case)
    assert numbers(breakdown(review)["pathologist"]["signer"]) == [1, 1, 0, 0]
    seal(lab, supervisor)
    assert numbers(breakdown(review)["pathologist"]["signer"]) == [2, 2, 0, 0]


def test_the_breakdown_costs_the_same_for_more_rows(
    review, issue_report, target, colleague, biopsy
):
    case, _ = issue_report(moment(3, 22), moment(3, 26))
    target(case)
    breakdown(review)

    def cost():
        with CaptureQueriesContext(connection) as queries:
            breakdown(review)
        return len(queries)

    one = cost()
    issue_report(moment(3, 22), moment(3, 26), by=colleague)
    issue_report(moment(3, 22), moment(3, 26), by=colleague, case_type=biopsy)
    assert cost() == one
