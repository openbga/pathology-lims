"""The two dashboard figures open the same role-scoped sets as Outstanding findings."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import ROLES
from cases.tests.test_correction_services import cancel, correct, move
from cases.tests.test_correction_services import other_patient as other_patient
from core import dashboards
from reports import calls
from reports.call_queue import ROUTE, Scope, _present, outstanding_cases
from reports.dashboard import ALL_OUTSTANDING_FINDINGS, MY_OUTSTANDING_FINDINGS
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import grant_sign_out, sign
from reports.tests.test_call_history import (
    DESCRIPTION,
    MESSAGE,
    raising,
    recording,
    retracting,
    voiding,
)
from reports.tests.test_call_history import recipient as recipient
from signout.services import assign_case
from signout.tests.test_dashboard import new_case
from signout.tests.test_dashboard import urgent as urgent

pytestmark = pytest.mark.django_db
MINE = MY_OUTSTANDING_FINDINGS.key
ALL = ALL_OUTSTANDING_FINDINGS.key


def dashboard(client, reader, role=None):
    client.force_login(reader)
    response = client.get(reverse("dashboard"), {"role": role} if role else {})
    assert response.status_code == 200
    return {entry["key"]: entry for entry in response.context["figures"]}


def displayed(client, url):
    response = client.get(url)
    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    return response.context["page_obj"], response


def compare(client, figure, *, cases, ahead, oldest, demo=0):
    case_ids = [case.pk for case in cases]
    assert figure["count"] == len(case_ids)
    assert figure["ahead"] == len(ahead)
    assert figure["oldest_at"] == oldest
    assert figure["demonstration"] == demo
    page, response = displayed(client, figure["url"])
    assert page.paginator.count == figure["count"]
    assert [row["pk"] for row in page] == case_ids
    for case in cases:
        assert reverse("reports:call_log", args=[case.pk]).encode() in response.content
    ahead_page, _ = displayed(client, figure["ahead_url"])
    assert ahead_page.paginator.count == figure["ahead"]
    assert [row["pk"] for row in ahead_page] == [case.pk for case in ahead]
    return response


@pytest.fixture
def more_cases(accessioner, accession_args, punch, formalin, supervisor):
    def make(owner, **changes):
        case = new_case(accessioner, accession_args, punch, formalin, hours=1, **changes)
        assign_case(actor=supervisor, case_id=case.pk, pathologist=owner.pk, seen=None)
        return case

    return make


def test_episodes_count_once_until_communicated_and_the_first_unanswered_flag_sets_age(
    client,
    assigned,
    signer,
    supervisor,
    recipient,
    accessioner,
    pathologist_two,
    more_cases,
    routine,
    urgent,
):
    urgent.position = routine.position - 1
    urgent.save(update_fields=["position"])
    priority_case = more_cases(pathologist_two, priority=urgent, demonstration=True)
    old = calls.raise_finding(**raising(signer, assigned))
    second = calls.raise_finding(**raising(signer, assigned, "Second synthetic follow-up."))
    other = calls.raise_finding(**raising(pathologist_two, priority_case))
    calls.record_call(**recording(accessioner, assigned, recipient))
    response = compare(
        client, dashboard(client, signer)[MINE], cases=[assigned], ahead=[], oldest=old.recorded_at
    )
    for private in (DESCRIPTION, MESSAGE, recipient.name, assigned.patient.number):
        assert private.encode() not in response.content

    first_call = calls.record_call(**recording(accessioner, assigned, recipient, flag=old))
    fixed = calls.record_call(
        **recording(accessioner, assigned, recipient, prior=first_call, read_back=True)
    )
    compare(
        client,
        dashboard(client, supervisor)[ALL],
        cases=[assigned, priority_case],
        ahead=[priority_case],
        oldest=second.recorded_at,
        demo=1,
    )
    second_call = calls.record_call(**recording(accessioner, assigned, recipient, flag=second))
    compare(
        client,
        dashboard(client, supervisor)[ALL],
        cases=[priority_case],
        ahead=[priority_case],
        oldest=other.recorded_at,
        demo=1,
    )
    calls.void_call(**voiding(accessioner, fixed))
    compare(
        client, dashboard(client, signer)[MINE], cases=[assigned], ahead=[], oldest=old.recorded_at
    )
    calls.retract_finding(**retracting(signer, old))
    assert second_call.finding_id == second.pk
    response = compare(client, dashboard(client, signer)[MINE], cases=[], ahead=[], oldest=None)
    assert b"No outstanding findings" in response.content


@pytest.mark.parametrize("role", ROLES)
def test_flags_and_scope_are_authorized_per_role(client, make_user, role, assigned, signer):
    calls.raise_finding(**raising(signer, assigned))
    reader = make_user("queue-" + role, role)
    figures = dashboard(client, reader)
    assert (MINE in figures) == (role == "pathologist")
    assert (ALL in figures) == (role == "supervisor")
    for scope, can_see in (
        (Scope.MINE, role == "pathologist"),
        (Scope.ALL, role in {"admin", "supervisor"}),
    ):
        response = client.get(reverse(ROUTE), {"scope": scope})
        assert response.status_code == (200 if can_see else 403)
        if can_see:
            assert response.context["page_obj"].paginator.count == int(scope is Scope.ALL)
    if role == "admin":
        assert MINE not in dashboard(client, reader, "pathologist")
        assert dashboard(client, reader, "supervisor")[ALL]["count"] == 1


def test_captured_links_recheck_grants_and_reassignment(
    client, assigned, signer, pathologist_two, supervisor
):
    flag = calls.raise_finding(**raising(signer, assigned))
    mine = dashboard(client, signer)[MINE]
    log = reverse("reports:call_log", args=[assigned.pk])
    opts = {
        "actor": supervisor,
        "case_id": assigned.pk,
        "pathologist": pathologist_two.pk,
        "seen": flag.assignment_id,
        "reason": "Synthetic reassignment",
    }
    assign_case(**opts)
    assert displayed(client, mine["url"])[0].paginator.count == 0
    compare(
        client,
        dashboard(client, pathologist_two)[MINE],
        cases=[assigned],
        ahead=[],
        oldest=flag.recorded_at,
    )
    pathologist_two.is_active = False
    pathologist_two.save(update_fields=["is_active"])
    compare(
        client,
        dashboard(client, supervisor)[ALL],
        cases=[assigned],
        ahead=[],
        oldest=flag.recorded_at,
    )
    client.force_login(signer)
    signer.groups.remove(Group.objects.get(name="pathologist"))
    signer.groups.add(Group.objects.get(name="supervisor"))
    assert client.get(mine["url"]).status_code == 403
    assert client.get(log).status_code == 200  # independent right to read the log
    signer.groups.remove(Group.objects.get(name="supervisor"))
    signer.groups.add(Group.objects.get_or_create(name="billing")[0])
    assert client.get(mine["url"]).status_code == 403
    assert client.get(log).status_code == 403
    with pytest.raises(PermissionDenied):
        outstanding_cases(supervisor, "mine")


def test_both_scopes_remain_explicit_for_a_person_with_both_roles(
    client, assigned, signer, pathologist_two, more_cases
):
    calls.raise_finding(**raising(signer, assigned))
    other = more_cases(pathologist_two)
    calls.raise_finding(**raising(pathologist_two, other))
    signer.groups.add(Group.objects.get(name="supervisor"))
    mine = dashboard(client, signer, "pathologist")[MINE]
    all_cases = dashboard(client, signer, "supervisor")[ALL]
    assert [row["pk"] for row in displayed(client, mine["url"])[0]] == [assigned.pk]
    assert [row["pk"] for row in displayed(client, all_cases["url"])[0]] == [assigned.pk, other.pk]
    assert client.get(reverse(ROUTE) + "?scope=all&scope=mine").status_code == 400
    assert client.get(reverse(ROUTE), {"scope": "missing"}).status_code == 400


def test_signed_cases_stay_on_the_list_and_cancelled_cases_keep_only_history(
    client, drafted, signer, supervisor, more_cases, synthetic_pdf
):
    signed_flag = calls.raise_finding(**raising(signer, drafted))
    issued = sign(grant_sign_out(signer), drafted)
    cancelled = more_cases(signer)
    calls.raise_finding(**raising(signer, cancelled))
    cancel(supervisor, cancelled)
    compare(
        client,
        dashboard(client, signer)[MINE],
        cases=[drafted],
        ahead=[],
        oldest=signed_flag.recorded_at,
    )
    compare(
        client,
        dashboard(client, supervisor)[ALL],
        cases=[drafted],
        ahead=[],
        oldest=signed_flag.recorded_at,
    )
    signed = client.get(reverse("reports:call_log", args=[drafted.pk]))
    assert signed.context["case"]["latest_number"] == issued.number
    assert b"Signed out" in signed.content
    history = client.get(reverse("reports:call_log", args=[cancelled.pk]))
    assert history.status_code == 200 and b"Cancelled" in history.content
    assert not history.context["entries"][0]["outstanding"]


@pytest.mark.parametrize("change_patient", [True, False], ids=["patient", "ordering-site"])
def test_earlier_scope_flag_stays_outstanding_until_explicitly_reviewed(
    change_patient,
    client,
    assigned,
    patient,
    other_patient,
    recipient,
    clinic_site,
    signer,
    supervisor,
    accessioner,
):
    flag = calls.raise_finding(**raising(signer, assigned))
    if change_patient:
        move(supervisor, assigned, patient, other_patient)
    else:
        correct(supervisor, assigned, details={"site": clinic_site.pk})
    figure = dashboard(client, supervisor)[ALL]
    compare(client, figure, cases=[assigned], ahead=[], oldest=flag.recorded_at)
    log = client.get(reverse("reports:call_log", args=[assigned.pk]))
    assert b"Earlier patient or ordering site" in log.content
    assert log.context["findings"][0]["outstanding"]
    with pytest.raises(ValidationError):
        calls.record_call(**recording(accessioner, assigned, recipient, flag=flag))
    assert displayed(client, figure["url"])[0].paginator.count == 1
    calls.retract_finding(**retracting(signer, flag))
    assert displayed(client, figure["url"])[0].paginator.count == 0


def test_list_and_figures_have_constant_queries_from_one_to_forty_cases(
    client, assigned, signer, supervisor, more_cases, urgent
):
    calls.raise_finding(**raising(signer, assigned))

    def observe(user, key):
        figure = dashboard(client, user)[key]
        with CaptureQueriesContext(connection) as overview:
            response = client.get(reverse("dashboard"))
            assert response.status_code == 200
        with CaptureQueriesContext(connection) as queue:
            page, _ = displayed(client, figure["url"])
        return (len(overview), len(queue)), figure["count"], page

    first = {MINE: observe(signer, MINE)[0], ALL: observe(supervisor, ALL)[0]}
    cases = [assigned]
    for index in range(39):
        case = more_cases(signer, **({"priority": urgent} if index % 3 == 0 else {}))
        calls.raise_finding(**raising(signer, case))
        cases.append(case)
    for user, key in ((signer, MINE), (supervisor, ALL)):
        queries, count, queue = observe(user, key)
        assert queries == first[key]
        assert count == queue.paginator.count == 40
        assert [row["pk"] for row in queue] == [case.pk for case in cases[:25]]

    page, _ = displayed(client, reverse(ROUTE) + "?scope=all&sort=-flagged&page=2")
    assert list(row["pk"] for row in page) == [case.pk for case in reversed(cases[:15])]
    matching, _ = displayed(
        client, reverse(ROUTE, query={"scope": "all", "q": cases[-1].number.lower()})
    )
    assert [row["pk"] for row in matching] == [cases[-1].pk]
    empty, response = displayed(client, reverse(ROUTE, query={"q": "UNKNOWN9999"}))
    assert empty.paginator.count == 0 and b"No cases match these filters" in response.content
    empty, response = displayed(client, reverse(ROUTE, query={"ahead": "unrecognized"}))
    assert empty.paginator.count == 0 and b"These filters cannot be applied" in response.content


def test_queue_failure_leaves_other_dashboard_sections_visible(
    client, supervisor, monkeypatch, caplog
):
    def fail(_reading):
        raise DatabaseError(DESCRIPTION)

    monkeypatch.setitem(dashboards._FIGURES, ALL, replace(ALL_OUTSTANDING_FINDINGS, rows=fail))
    client.force_login(supervisor)
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    sections = {section["key"]: section for section in response.context["sections"]}
    assert sections["at_risk"]["failed"]
    assert not sections["work"]["failed"] and not sections["performance"]["failed"]
    assert ALL in caplog.text
    assert DESCRIPTION not in caplog.text and DESCRIPTION.encode() not in response.content


def test_repeated_laboratory_hour_has_distinct_display_names(settings):
    settings.TIME_ZONE = "America/New_York"
    instants = [datetime(2026, 11, 1, hour, 30, tzinfo=UTC) for hour in (5, 6)]
    rows = _present([{"oldest_flagged_at": instant} for instant in instants])
    assert [row["oldest_flagged_text"] for row in rows] == [
        "2026-11-01 01:30 EDT",
        "2026-11-01 01:30 EST",
    ]
