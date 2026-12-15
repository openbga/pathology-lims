"""Workload dashboard links use the same counts and threshold as their destination lists."""

from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlsplit

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ROLES
from cases.days import laboratory_date
from core.audit import record_event
from core.dashboards import figures_for
from core.demo import SEAL_ACTION, seal_for
from cytology.workload import assess_limit, declare_day
from cytology.workload_selectors import day_for, limits_for, missing_days
from histology.tests.conftest import demonstration_patient as demonstration_patient
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import done
from reports.tests.conftest import lab as lab

from .screen_helpers import checked_direct as checked_direct
from .screen_helpers import details, direct, screen
from .test_workload_selectors import admin as admin
from .test_workload_selectors import setup_limit
from .test_workload_selectors import supervision_grant as supervision_grant
from .test_workload_selectors import workload_supervisor as workload_supervisor

pytestmark = pytest.mark.django_db
SLIDES = "my_workload_slides"
MISSING = "my_workload_missing_days"
DUE = "workload_limits_due"


def dashboard(client):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    return response, {figure["key"]: figure for figure in response.context["figures"]}


def checked_case(accessioner, accession_args, case_type, screener, histotechnologist, he, **values):
    case = accession_case(actor=accessioner, **(accession_args(case_type=case_type) | values))
    part = case.parts.get()
    details(screener, part)
    slide = direct(screener, part, he)
    done(histotechnologist, case, slide)
    return case


def linked(client, figure, route, query, fragment=""):
    url = urlsplit(figure["url"])
    assert (url.path, url.query, url.fragment) == (reverse(route), query, fragment)
    response = client.get(figure["url"])
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    if fragment:
        assert f'id="{fragment}"'.encode() in response.content
    return response


def test_screener_rolling_and_missing_figures_follow_the_linked_readers(
    client,
    lab,
    admin,
    workload_supervisor,
    screener,
    histotechnologist,
    accessioner,
    accession_args,
    nongyn,
    demonstration_patient,
    he,
):
    case = checked_case(
        accessioner,
        accession_args,
        nongyn,
        screener,
        histotechnologist,
        he,
        patient=demonstration_patient,
        demonstration=True,
    )
    screen(screener, case)
    client.force_login(screener)
    response, figures = dashboard(client)
    assert SLIDES not in figures
    assert "no-store" in response["Cache-Control"]
    now = response.context["calculated_at"]
    assert figures[MISSING]["count"] == len(missing_days(screener, now)) == 1
    assert figures[MISSING]["demonstration"] == 1
    missing_page = linked(
        client, figures[MISSING], "cytology:workload", "view=missing", "missing-hours"
    )
    assert len(missing_page.context["missing"]) == figures[MISSING]["count"]

    setup_limit(admin, workload_supervisor, screener)
    assert SLIDES not in dashboard(client)[1]
    today = laboratory_date(timezone.now())
    declare_day(actor=screener, day=today, hours=Decimal("4"), expected_revision=0)

    response, figures = dashboard(client)
    now = response.context["calculated_at"]
    day = day_for(screener, screener.pk, today, now)
    assert figures[SLIDES]["count"] == sum(row.slide_count for row in day.rolling_events) == 1
    assert figures[SLIDES]["setting"] == f"{day.state.allowance} slides" == "32 slides"
    assert figures[SLIDES]["demonstration"] == 1
    assert figures[MISSING]["count"] == len(missing_days(screener, now)) == 0
    rolling_page = linked(client, figures[SLIDES], "cytology:workload", "view=rolling", "rolling")
    destination = rolling_page.context["reading"]
    assert (
        sum(event.slide_count for event in destination.rolling_events) == figures[SLIDES]["count"]
    )

    record_event(actor=admin, action=SEAL_ACTION, obj=lab, after={"seal": seal_for(lab, admin)})
    assert dashboard(client)[1][SLIDES]["setting"] == "32 slides (demonstration)"


def test_supervision_figure_links_overdue_and_due_assessments_on_each_staff_role_page(
    client, admin, workload_supervisor, screener, supervision_grant
):
    assert all(DUE in {figure.key for figure in figures_for(role)} for role in ROLES)
    client.force_login(workload_supervisor)
    assert DUE not in dashboard(client)[1]
    today = laboratory_date(timezone.now())
    setup_limit(
        admin, workload_supervisor, screener, months=1, assessed_on=today - timedelta(days=60)
    )
    response, figures = dashboard(client)
    assert response.context["role"] == "billing"
    assert figures[DUE]["area"] == "cytology_supervision"
    now = response.context["calculated_at"]
    due = limits_for(workload_supervisor, laboratory_date(now), due=True)
    assert figures[DUE]["count"] == due.due_count == len(due.rows) == 1
    assert due.unassessed_count == 1
    assert figures[DUE]["setting"] == "1 calendar month"
    due_page = linked(client, figures[DUE], "cytology:workload-limits", "due=yes")
    assert len(due_page.context["reading"].rows) == figures[DUE]["count"]

    workload_supervisor.user_permissions.remove(supervision_grant)
    assert DUE not in dashboard(client)[1]
    client.force_login(admin)
    assert DUE not in dashboard(client)[1]


def test_rolling_and_missing_dashboard_cost_is_the_same_for_one_and_forty_cases(
    client,
    admin,
    workload_supervisor,
    screener,
    cyto_case,
    checked_direct,
    accessioner,
    accession_args,
    nongyn,
    histotechnologist,
    he,
):
    setup_limit(admin, workload_supervisor, screener)
    declare_day(
        actor=screener, day=laboratory_date(timezone.now()), hours=Decimal("8"), expected_revision=0
    )
    screen(screener, cyto_case)
    client.force_login(screener)
    dashboard(client)  # Warm the request caches before measuring either population.
    with CaptureQueriesContext(connection) as single:
        assert dashboard(client)[1][SLIDES]["count"] == 1

    for _ in range(39):
        case = checked_case(accessioner, accession_args, nongyn, screener, histotechnologist, he)
        screen(screener, case)
    with CaptureQueriesContext(connection) as forty:
        assert dashboard(client)[1][SLIDES]["count"] == 40

    assert len(single) == len(forty)
    queries = [query["sql"] for query in forty.captured_queries]
    assert sum("FROM cytology_workload_state(" in query for query in queries) == 1
    assert sum("WITH work AS" in query for query in queries) == 1


def test_due_dashboard_cost_is_the_same_for_one_and_forty_due_assessments(
    client, admin, workload_supervisor, screener, make_user
):
    today = laboratory_date(timezone.now())
    assessed_on = today - timedelta(days=60)
    setup_limit(admin, workload_supervisor, screener, months=1, assessed_on=assessed_on)
    client.force_login(workload_supervisor)
    dashboard(client)  # Warm the request caches before measuring either population.
    with CaptureQueriesContext(connection) as single:
        assert dashboard(client)[1][DUE]["count"] == 1

    for index in range(39):
        user = make_user(f"due-screener-{index}", "cytotechnologist")
        assess_limit(
            actor=workload_supervisor,
            user_id=user.pk,
            limit=60,
            assessed_on=assessed_on,
            expected_revision=0,
        )
    with CaptureQueriesContext(connection) as forty:
        assert dashboard(client)[1][DUE]["count"] == 40

    assert len(single) == len(forty)
    queries = [query["sql"] for query in forty.captured_queries]
    assert sum('FILTER (WHERE "due_on"' in query for query in queries) == 1
