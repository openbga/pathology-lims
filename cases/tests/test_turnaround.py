"""Due dates from the laboratory's turnaround targets (cases.turnaround): the working-day count,
the date windows the lists filter by, the case list's Due filter and column, the case page's due
date, and the supervisor's Work in progress by stage with its Overdue / Due today column, each
count opening the list that shows the same cases. Synthetic data only."""

import datetime

import pytest
from django.db import connection
from django.db.models import Q
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases import turnaround
from cases.days import laboratory_date, laboratory_zone
from cases.models import Case
from cases.services import accession_case
from catalog.turnaround import create_target, save_calendar

pytestmark = pytest.mark.django_db

EVERY_DAY = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WEEKDAYS = EVERY_DAY[:5]


def calendar(weekdays=(0, 1, 2, 3, 4), holidays=(), targets=None):
    return turnaround.Turnaround(
        weekdays=frozenset(weekdays), holidays=frozenset(holidays), targets=targets or {}
    )


# --- The working-day count and its windows -------------------------------------------------------


def test_the_start_day_does_not_count_and_weekends_and_holidays_are_skipped():
    week = calendar(holidays={datetime.date(2027, 1, 1)})  # a Friday
    thursday = datetime.date(2026, 12, 31)
    assert week.add(thursday, 1) == datetime.date(2027, 1, 4)  # Friday is a holiday: Monday
    friday = datetime.date(2026, 12, 18)
    assert week.add(friday, 1) == datetime.date(2026, 12, 21)
    assert week.add(friday, 2) == datetime.date(2026, 12, 22)
    saturday = datetime.date(2026, 12, 19)
    assert week.add(saturday, 1) == datetime.date(2026, 12, 21)  # counted from the next workday
    assert week.before(datetime.date(2026, 12, 21), 1) == friday
    assert week.before(datetime.date(2026, 12, 21), 0) == datetime.date(2026, 12, 21)


@pytest.mark.parametrize(
    "weekdays,holidays",
    [
        ((0, 1, 2, 3, 4), ()),
        ((0, 1, 2, 3, 4), (datetime.date(2026, 12, 25), datetime.date(2027, 1, 1))),
        ((6, 0, 1, 2, 3), (datetime.date(2026, 12, 23),)),  # a Sunday-to-Thursday week
        ((2,), ()),  # one working day a week
        (range(7), (datetime.date(2026, 12, 20),)),
    ],
)
def test_the_windows_say_exactly_what_the_due_date_says(weekdays, holidays):
    """For every laboratory day and start day across six weeks, and targets of 1 to 4 days: a
    start day is in the overdue window exactly when its due date has passed, and in the due-today
    window exactly when its due date is that day. The lists filter by these windows."""
    week = calendar(weekdays, holidays)
    first = datetime.date(2026, 12, 1)
    days = [first + datetime.timedelta(days=offset) for offset in range(42)]
    for working_days in range(1, 5):
        for today in days[14:]:
            overdue_before, today_from, today_before = week.window(working_days, today)
            for start in days:
                due = week.add(start, working_days)
                assert (start < overdue_before) == (due < today), (working_days, today, start)
                in_today = today_from is not None and today_from <= start < today_before
                assert in_today == (due == today), (working_days, today, start)


def test_a_calendar_without_working_days_gives_no_due_date_and_no_condition():
    empty = turnaround.NONE
    assert not empty.configured
    assert empty.due(1, 1, timezone.now(), datetime.date(2026, 12, 1)) == (None, None)
    assert str(empty.condition(turnaround.OVERDUE, datetime.date(2026, 12, 16))) == str(
        Q(pk__in=[])
    )


# --- Cases, the list and the page ----------------------------------------------------------------


@pytest.fixture
def every_day(supervisor):
    """A seven-day working week with no holiday, so due dates do not depend on today's weekday."""
    save_calendar(actor=supervisor, expected_revision=0, reason="", weekdays=EVERY_DAY, holidays=[])


def at_noon(days_ago):
    day = laboratory_date(timezone.now()) - datetime.timedelta(days=days_ago)
    return datetime.datetime.combine(day, datetime.time(12), tzinfo=laboratory_zone())


def accession(accessioner, accession_args, days_ago, **changes):
    received = at_noon(days_ago)
    if days_ago == 0 and received > timezone.now():
        received = timezone.now() - datetime.timedelta(minutes=5)
    changes.setdefault("collected_on", laboratory_date(received))
    return accession_case(actor=accessioner, **accession_args(received_at=received, **changes))


def listed(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.context["page_obj"].paginator.count


@pytest.fixture
def due_cases(every_day, supervisor, accessioner, accession_args, surgical, nongyn, routine, stat):
    """Surgical routine: 1 working day from receipt. Surgical STAT: 3 from receipt.
    Non-gynecologic routine: 2 from collection. Non-gynecologic STAT: no target."""
    create_target(
        actor=supervisor, case_type=surgical, priority=routine, working_days=1,
        starts_from="received",
    )  # fmt: skip
    create_target(
        actor=supervisor, case_type=surgical, priority=stat, working_days=3,
        starts_from="received",
    )  # fmt: skip
    create_target(
        actor=supervisor, case_type=nongyn, priority=routine, working_days=2,
        starts_from="collected",
    )  # fmt: skip
    today = laboratory_date(timezone.now())
    return {
        "overdue": accession(accessioner, accession_args, 3),  # due 2 days ago
        "today": accession(accessioner, accession_args, 1),  # due today
        "later": accession(accessioner, accession_args, 0),  # due tomorrow
        "stat_today": accession(accessioner, accession_args, 3, priority=stat),
        # Received yesterday, collected 4 days ago: counted from collection, overdue.
        "collected_overdue": accession(
            accessioner,
            accession_args,
            1,
            case_type=nongyn,
            collected_on=today - datetime.timedelta(days=4),
        ),
        "no_target": accession(accessioner, accession_args, 5, case_type=nongyn, priority=stat),
    }


def test_the_due_filter_keeps_the_cases_its_due_dates_say(client, supervisor, due_cases):
    client.force_login(supervisor)
    url = reverse("cases:list")
    overdue = client.get(url, {"due": "overdue"}).context["page_obj"]
    assert {row["case_pk"] for row in overdue} == {
        due_cases["overdue"].pk,
        due_cases["collected_overdue"].pk,
    }
    assert all(row["due"].state == "overdue" for row in overdue)
    today = client.get(url, {"due": "today"}).context["page_obj"]
    assert {row["case_pk"] for row in today} == {due_cases["today"].pk, due_cases["stat_today"].pk}
    assert all(row["due"].label == "Due today" for row in today)
    rows = {row["case_pk"]: row for row in client.get(url).context["page_obj"]}
    assert rows[due_cases["later"].pk]["due"].label == "Due in 1 d"
    assert rows[due_cases["no_target"].pk]["due"] is None
    assert listed(client, url + "?due=bogus") == 0


def test_a_receipt_just_after_the_laboratorys_midnight_starts_on_that_day(
    client, supervisor, every_day, accessioner, accession_args, surgical, routine
):
    create_target(
        actor=supervisor, case_type=surgical, priority=routine, working_days=1,
        starts_from="received",
    )  # fmt: skip
    today = laboratory_date(timezone.now())
    zone = laboratory_zone()
    midnight = datetime.datetime.combine(
        today - datetime.timedelta(days=1), datetime.time(), tzinfo=zone
    )
    before = accession_case(
        actor=accessioner,
        **accession_args(
            received_at=midnight - datetime.timedelta(minutes=1),
            collected_on=today - datetime.timedelta(days=2),
        ),
    )
    after = accession_case(
        actor=accessioner,
        **accession_args(
            received_at=midnight + datetime.timedelta(minutes=1),
            collected_on=today - datetime.timedelta(days=1),
        ),
    )
    client.force_login(supervisor)
    url = reverse("cases:list")
    assert [row["case_pk"] for row in client.get(url, {"due": "overdue"}).context["page_obj"]] == [
        before.pk
    ]
    assert [row["case_pk"] for row in client.get(url, {"due": "today"}).context["page_obj"]] == [
        after.pk
    ]


def test_a_signed_out_or_cancelled_case_is_never_overdue(
    client, supervisor, due_cases, monkeypatch
):
    from cases import status

    overdue = due_cases["overdue"]
    closed = status.Stage("closed_test", "Closed for the test", Q(pk=overdue.pk), closed=True)
    monkeypatch.setattr(status, "STAGES", [*status.STAGES, closed])
    client.force_login(supervisor)
    shown = client.get(reverse("cases:list"), {"due": "overdue"}).context["page_obj"]
    assert overdue.pk not in {row["case_pk"] for row in shown}
    assert len(shown) == 1


def test_the_case_page_shows_an_open_cases_due_date_and_target(client, supervisor, due_cases):
    client.force_login(supervisor)
    response = client.get(reverse("cases:detail", args=[due_cases["overdue"].pk]))
    due = response.context["due"]
    assert due.state == "overdue" and due.label == "Overdue 2 d"
    body = response.content.decode()
    assert "Overdue 2 d" in body and "Turnaround target: 1 working day from receipt" in body
    response = client.get(reverse("cases:detail", args=[due_cases["no_target"].pk]))
    assert response.context["due"] is None
    assert "Turnaround target:" not in response.content.decode()


def test_no_due_date_until_the_working_days_are_set(
    client, supervisor, accessioner, accession_args, surgical, routine
):
    case = accession(accessioner, accession_args, 3)
    create_target(
        actor=supervisor, case_type=surgical, priority=routine, working_days=1,
        starts_from="received",
    )  # fmt: skip
    client.force_login(supervisor)
    assert listed(client, reverse("cases:list") + "?due=overdue") == 0
    assert client.get(reverse("cases:detail", args=[case.pk])).context["due"] is None


# --- The supervisor's Work in progress by stage ---------------------------------------------------


def stage_table(client, supervisor):
    client.force_login(supervisor)
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    figure = {figure["key"]: figure for figure in response.context["figures"]}["work_by_stage"]
    return figure, response.content.decode()


def test_overdue_and_due_today_by_stage_open_the_list_with_that_status_and_due_state(
    client, supervisor, due_cases
):
    figure, body = stage_table(client, supervisor)
    assert figure["due_columns"]
    totals = {"overdue": 0, "today": 0}
    for row in figure["rows"]:
        for due in row["due"]:
            assert listed(client, due["url"]) == due["count"], (row["code"], due["state"])
            assert f'href="{due["url"].replace("&", "&amp;")}"' in body
            totals[due["state"]] += due["count"]
    assert totals == {"overdue": 2, "today": 2}
    assert 'scope="col">Overdue / Due today</th>' in body


def test_the_due_columns_are_hidden_until_a_target_is_active(
    client, supervisor, every_day, accessioner, accession_args
):
    accession(accessioner, accession_args, 3)
    figure, body = stage_table(client, supervisor)
    assert not figure["due_columns"]
    assert all(row["due"] == [] for row in figure["rows"])
    assert 'scope="col">Overdue / Due today</th>' not in body


def test_the_supervisor_page_runs_as_many_queries_for_six_cases_as_for_forty(
    client, supervisor, due_cases, accessioner, accession_args, stat
):
    client.force_login(supervisor)

    def queries():
        client.get(reverse("dashboard"))
        with CaptureQueriesContext(connection) as captured:
            assert client.get(reverse("dashboard")).status_code == 200
        return len(captured.captured_queries)

    one = queries()
    for days in range(34):
        accession(accessioner, accession_args, days % 6, **({"priority": stat} if days % 2 else {}))
    assert Case.objects.count() == 40
    assert queries() == one
