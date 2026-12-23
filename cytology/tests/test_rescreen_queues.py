"""The rescreening lists and figures follow current, authorized work."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from functools import partial

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import RESCREEN_CYTOLOGY_CAPABILITY
from cases.days import laboratory_date
from cases.tests.issued import cancel_case
from catalog.models import Priority
from cytology.rescreen import record_rescreen, rescreen_state
from cytology.workload import declare_day
from histology.tests.conftest import he as he
from histology.tests.test_dashboard import EXPECTED as ROLE_FIGURES
from reports.tests.conftest import grant_sign_out
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from .primary_helpers import choices, grant, ready_case, screen
from .rescreen_helpers import authorize, configure, decide, draw, rescreen, rescreen_form
from .test_workload_selectors import admin as admin
from .test_workload_selectors import setup_limit
from .test_workload_selectors import supervision_grant as supervision_grant
from .test_workload_selectors import workload_supervisor as workload_supervisor

pytestmark = pytest.mark.django_db
WAITING = "negative_to_rescreen"
CHANGED = "rescreens_changed_category"
RESCREENING = "cytology:rescreening"


@pytest.fixture
def prepared(accessioner, accession_args, screener, histotechnologist, he):
    def make(**changes):
        return ready_case(
            accessioner,
            partial(accession_args, **changes),
            screener,
            histotechnologist,
            he,
            parts=1,
        )

    return make


@pytest.fixture
def reviewer(make_user):
    return authorize(make_user("independent-rescreener", "billing"))


def figures(client):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert not response.context["failed"]
    return {figure["key"]: figure for figure in response.context["figures"]}


def assert_work(client, key, cases=(), times=(), *, ahead=(), demonstration=0):
    current = figures(client)
    figure = current[key]
    queue, area, word = (
        ("waiting", "screening", "selected")
        if key == WAITING
        else ("changed", "cytology_supervision", "rescreened")
    )
    assert figure["area"] == area
    assert figure["oldest_word"] == word
    assert figure["oldest_at"] == min(times, default=None)
    assert figure["count"] == len(cases)
    assert figure["demonstration"] == demonstration
    assert figure["ahead"] == len(ahead)
    queue_url = reverse(RESCREENING)
    assert figure["url"] == f"{queue_url}?queue={queue}"
    assert figure["ahead_url"] == f"{queue_url}?queue={queue}&ahead=yes"
    for url, expected in ((figure["url"], cases), (figure["ahead_url"], ahead)):
        response = client.get(url)
        assert response.status_code == 200
        assert "no-store" in response["Cache-Control"]
        page = response.context["page_obj"]
        assert page.paginator.count == len(expected)
        assert [row["pk"] for row in page] == [case.pk for case in expected]
        for row, case in zip(page, expected, strict=True):
            assert set(row) == {"pk", "number", "is_demonstration", "queued_at", "priority_name"}
            detail = reverse("cytology:rescreen", args=[case.pk])
            assert f'href="{detail}">{case.number}</a>'.encode() in response.content
        assert response.context["hidden"][0].value() == queue
    return current


def test_work_waits_for_selection_ignores_both_authors_and_moves_to_supervision(
    client,
    admin,
    supervisor,
    screener,
    reviewer,
    workload_supervisor,
    make_user,
    prepared,
    supervision_grant,
    patient,
    accessioner,
):
    first_author = authorize(screener)
    current_author = authorize(make_user("replacement-screener", "cytotechnologist"))
    confirmer = grant_sign_out(make_user("confirming-pathologist", "pathologist"))
    confirmer.user_permissions.add(supervision_grant)
    confirmation = reverse("cytology:screening", query={"queue": "confirmation"})
    primary, adequacy = choices(supervisor)
    alternate, _ = choices(supervisor, allow_release=False, suffix="ALT")
    grant(supervisor, first_author)
    grant(supervisor, current_author)
    oldest = prepared()
    screen(first_author, oldest, primary, adequacy)
    assert rescreen_state(oldest.pk).stage == "setup"
    client.force_login(reviewer)
    assert_work(client, WAITING)
    configure(admin, 100)
    first_selected = rescreen_state(oldest.pk).selected_at

    urgent = Priority.objects.create(code="ASAP", name="As soon as possible", position=1)
    newest = prepared(priority=urgent)
    screen(first_author, newest, primary, adequacy)
    assert rescreen_state(newest.pk).stage == "draw"
    assert_work(client, WAITING, [oldest], [first_selected])
    draw(reviewer, newest)
    second_selected = rescreen_state(newest.pk).selected_at
    assert first_selected < second_selected
    screen(first_author, oldest, action="void", reason="Example withdrawal.")
    screen(current_author, oldest, primary, adequacy, reason="New current screening.")
    assert_work(
        client, WAITING, [oldest, newest], [first_selected, second_selected], ahead=[newest]
    )

    target = client.get(reverse(RESCREENING), {"queue": "waiting", "q": newest.number.lower()})
    assert [row["pk"] for row in target.context["page_obj"]] == [newest.pk]
    assert target.context["hidden"][0].value() == "waiting"
    for value in (
        patient.number,
        "Zzcasefamily",
        "Qqcasegiven",
        primary.wording,
        alternate.wording,
    ):
        assert value.encode() not in target.content
    invalid = client.get(reverse(RESCREENING), {"queue": "waiting", "priority": "missing"})
    assert invalid.context["filter_form"].errors
    assert list(invalid.context["page_obj"]) == []

    client.force_login(first_author)
    assert_work(client, WAITING)
    direct = reverse("cytology:screening", query={"queue": "direct"})
    assert not client.get(direct).context["page_obj"].paginator.count
    client.force_login(current_author)
    assert_work(client, WAITING, [newest], [second_selected], ahead=[newest])
    assert not client.get(direct).context["page_obj"].paginator.count

    client.force_login(reviewer)
    first_result = rescreen(reviewer, newest, alternate)
    assert_waiting = assert_work(client, WAITING, [oldest], [first_selected])
    assert CHANGED not in assert_waiting
    later_result = rescreen(reviewer, oldest, alternate)
    assert first_result.recorded_at < later_result.recorded_at
    assert_work(client, WAITING)

    client.force_login(confirmer)
    assert not client.get(confirmation).context["page_obj"].paginator.count
    assert figures(client)["gynecology_to_confirm"]["count"] == 0

    client.force_login(workload_supervisor)
    assert client.get(reverse(RESCREENING)).context["queues"][0]["label"] == "Changed"
    assert_work(
        client,
        CHANGED,
        [newest, oldest],
        [first_result.recorded_at, later_result.recorded_at],
        ahead=[newest],
    )
    decide(workload_supervisor, newest, primary)
    assert rescreen_state(newest.pk).route == "confirmation"
    assert_work(client, CHANGED, [oldest], [later_result.recorded_at])
    cancel_case(actor=accessioner, case_id=oldest.pk, reason="Example cancellation.")
    assert_work(client, CHANGED)
    workload_supervisor.user_permissions.remove(supervision_grant)
    assert CHANGED not in figures(client)
    assert client.get(reverse(RESCREENING, query={"queue": "changed"})).status_code == 403
    client.force_login(confirmer)
    assert [row["pk"] for row in client.get(confirmation).context["page_obj"]] == [newest.pk]
    assert figures(client)["gynecology_to_confirm"]["count"] == 1


def test_explicit_grant_needs_an_active_staff_role_and_is_rechecked_for_each_queue(
    client,
    reviewer,
    make_user,
    supervision_grant,
    admin,
):
    waiting = reverse(RESCREENING, query={"queue": "waiting"})
    changed = reverse(RESCREENING, query={"queue": "changed"})
    client.force_login(admin)
    assert client.get(waiting).status_code == client.get(changed).status_code == 403
    client.force_login(reviewer)
    assert client.get(reverse(RESCREENING)).status_code == 200
    assert client.get(changed).status_code == 403
    assert client.get(f"{waiting}&queue=changed").status_code == 400
    billing = set(ROLE_FIGURES["billing"])
    assert set(figures(client)) == billing | {WAITING, "my_workload_missing_days"}
    reviewer.user_permissions.add(supervision_grant)
    assert client.get(changed).status_code == 200
    assert client.get(waiting).context["queues"] == [
        {"label": "Waiting", "url": waiting, "current": True},
        {"label": "Changed", "url": changed, "current": False},
    ]
    rescreen_permission = reviewer.user_permissions.get(codename=RESCREEN_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=reviewer, permission=rescreen_permission, ends_at=timezone.now() - timedelta(hours=1)
    )
    assert client.get(waiting).status_code == 403
    assert client.get(changed).status_code == 200
    assert set(figures(client)) == billing | {CHANGED, "correlation_reviews_open"}
    reviewer.groups.clear()
    assert client.get(changed).status_code == 403
    unassigned = authorize(make_user("grant-without-staff-role"))
    client.force_login(unassigned)
    assert client.get(waiting).status_code == 403


def test_rescreener_workload_figures_use_recorded_review_and_their_own_hours(
    client,
    prepared,
    admin,
    supervisor,
    screener,
    reviewer,
    workload_supervisor,
):
    case = prepared()
    screen(screener, case, *choices(supervisor))
    configure(admin)
    rescreen(reviewer, case)
    client.force_login(reviewer)
    current = figures(client)
    assert current["my_workload_missing_days"]["count"] == 1
    assert "my_workload_slides" not in current
    setup_limit(admin, workload_supervisor, reviewer, maximum=64)
    declare_day(
        actor=reviewer, day=laboratory_date(timezone.now()), hours=Decimal("6"), expected_revision=0
    )
    current = figures(client)
    assert current["my_workload_missing_days"]["count"] == 0
    assert current["my_workload_slides"]["count"] == 1
    assert current["my_workload_slides"]["setting"] == "48 slides"


@pytest.mark.django_db(transaction=True)
def test_competing_rescreen_changes_the_open_queue_and_refuses_old_evidence(
    client,
    prepared,
    admin,
    supervisor,
    screener,
    reviewer,
    make_user,
):
    waiting = prepared()
    screen(screener, waiting, *choices(supervisor))
    configure(admin)
    other = authorize(make_user("second-rescreener", "histotechnologist"))
    stale = partial(record_rescreen, **rescreen_form(other, waiting))
    client.force_login(other)
    prior = rescreen_state(waiting.pk).selected_at
    assert_work(client, WAITING, [waiting], [prior])
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            rescreen(reviewer, waiting)
            pid, pending = submit(pool, stale)
            wait_for_block(pid, backend_pid(), pending)
        with pytest.raises(ValidationError) as error:
            pending.result(timeout=WAIT)
        assert error.value.code == "stale"
    assert_work(client, WAITING)


def test_each_figure_and_page_use_constant_queries_for_one_and_forty_cases(
    client,
    prepared,
    admin,
    supervisor,
    screener,
    reviewer,
    workload_supervisor,
):
    configure(admin, 100)
    primary, adequacy = choices(supervisor)
    alternate, _ = choices(supervisor, suffix="ALTCOUNT")

    def add():
        case = prepared()
        screen(screener, case, primary, adequacy)
        return case

    def read(route):
        with CaptureQueriesContext(connection) as captured:
            response = client.get(route)
        assert response.status_code == 200
        return response, [query["sql"] for query in captured.captured_queries]

    def verify(user, queue, key, expected):
        client.force_login(user)
        route = reverse(RESCREENING, query={"queue": queue})
        client.get(reverse("dashboard"))
        client.get(route)
        dashboard, dashboard_sql = read(reverse("dashboard"))
        worklist, worklist_sql = read(route)
        item = next(item for item in dashboard.context["figures"] if item["key"] == key)
        assert item["count"] == worklist.context["page_obj"].paginator.count == expected
        assert len(worklist.context["page_obj"]) == min(25, expected)
        (aggregate,) = [sql for sql in dashboard_sql if "cytology_rescreen_state" in sql]
        assert "COUNT(" in aggregate and "MIN(" in aggregate
        assert len([sql for sql in worklist_sql if "cytology_rescreen_state" in sql]) == 2
        return len(dashboard_sql), len(worklist_sql)

    first = add()
    draw(reviewer, first)
    one_waiting = verify(reviewer, "waiting", WAITING, 1)
    others = [add() for _ in range(39)]
    draw(reviewer, others[-1])
    all_waiting = verify(reviewer, "waiting", WAITING, 40)
    assert one_waiting == all_waiting

    rescreen(reviewer, first, alternate)
    one_changed = verify(workload_supervisor, "changed", CHANGED, 1)
    for case in others:
        rescreen(reviewer, case, alternate)
    all_changed = verify(workload_supervisor, "changed", CHANGED, 40)
    assert one_changed == all_changed
