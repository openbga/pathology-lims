"""Staff dashboard figures and their linked queues count the same protected work."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.db import DatabaseError, connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ROLES
from attachments.services import withdraw_attachment
from cases.days import laboratory_date, laboratory_zone
from cases.tests.issued import cancel_case
from catalog.models import Priority
from core import dashboards
from core.models import Lab
from histology.tests.helpers import accession_case
from reports.tests.conftest import sign
from requisitions import services

from .helpers import authorizing, contact, decided, oral, raised, withdrawing

pytestmark = pytest.mark.django_db
OPEN = "open_deficiencies"
HOLDS = "requisition_holds"
LATE = "oral_requests_past_limit"
ROUTES = ("requisitions:deficiencies", "requisitions:holds", "requisitions:oral-requests")


@pytest.fixture
def urgent():
    return Priority.objects.create(code="URGENT", name="Urgent", position=1)


def dashboard(client, user):
    client.force_login(user)
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert not response.context["failed"]
    return {item["key"]: item for item in response.context["figures"]}


def page(client, url, **query):
    response = client.get(url, query) if query else client.get(url)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    return response.context["page_obj"]


def check_figure(client, item, count, ahead, oldest):
    assert (item["count"], item["ahead"], item["oldest_at"]) == (count, ahead, oldest)
    assert page(client, item["ahead_url"]).paginator.count == ahead
    listed = page(client, item["url"])
    assert listed.paginator.count == count
    return listed


def test_overlapping_case_and_part_holds_are_grouped_only_for_the_supervisor_count(
    client,
    accessioner,
    supervisor,
    case,
    parts,
    accession_args,
    urgent,
    reason,
    participant,
    patient,
):
    other = accession_case(actor=accessioner, **accession_args(priority=urgent))
    first = raised(accessioner, case, reason)
    decided(accessioner, first)
    admin = raised(accessioner, case, reason, holding=False)
    case_hold = raised(accessioner, case, reason)
    part_hold = raised(accessioner, case, reason, parts[0])
    another = raised(accessioner, case, reason, parts[0])
    for _ in range(2):
        contact(accessioner, part_hold, participant)
    urgent_hold = raised(accessioner, other, reason)
    figures = dashboard(client, accessioner)
    assert HOLDS not in figures
    item = figures[OPEN]
    rows = check_figure(client, item, 5, 1, admin.raised_at)
    assert [row["designator"] for row in rows] == [None, None, "A", "A", None]
    assert item["holding"] == page(client, item["holding_url"]).paginator.count == 4
    assert page(client, item["url"], holding="no").paginator.count == 1
    assert page(client, item["url"], q=case.number, holding="yes").paginator.count == 3
    assert set(rows[0]) == {
        "case_number",
        "case_pk",
        "demonstration",
        "priority_name",
        "reason_name",
        "designator",
        "holding",
        "raised_at",
    }
    response = client.get(item["url"]).content.decode()
    link = reverse("cases:detail", args=[case.pk], fragment="requisition-deficiencies")
    assert response.count(f'href="{link}"') == 4
    assert reason.name in response
    for private in (admin.note, participant.name, patient.number, patient.family_name):
        assert private not in response

    figures = dashboard(client, supervisor)
    assert OPEN not in figures and LATE not in figures
    held = check_figure(client, figures[HOLDS], 2, 1, case_hold.raised_at)
    assert [(row["case_pk"], row["hold_count"]) for row in held] == [(case.pk, 3), (other.pk, 1)]
    assert f'href="{link}"' in client.get(figures[HOLDS]["url"]).content.decode()
    decided(accessioner, case_hold)
    held = check_figure(client, dashboard(client, supervisor)[HOLDS], 2, 1, part_hold.raised_at)
    assert held[0]["hold_count"] == 2
    decided(accessioner, part_hold)
    decided(accessioner, another)
    check_figure(client, dashboard(client, supervisor)[HOLDS], 1, 1, urgent_hold.raised_at)
    decided(accessioner, urgent_hold)
    check_figure(client, dashboard(client, supervisor)[HOLDS], 0, 0, None)
    item = dashboard(client, accessioner)[OPEN]
    assert item["holding"] == 0 and item["count"] == 1
    assert "0 holding" in client.get(reverse("dashboard")).content.decode()


def test_no_limit_keeps_all_pending_available_and_old_links_fail_closed(client, accessioner, case):
    oral(accessioner, case)
    lab = Lab.objects.create(name="Example Laboratory")
    assert LATE not in dashboard(client, accessioner)
    url = reverse(ROUTES[2])
    all_pending = client.get(url)
    assert all_pending.context["page_obj"].paginator.count == 1
    assert b'name="limit"' not in all_pending.content
    assert b"#oral-request" in all_pending.content
    # Help describes both statuses even when the laboratory has no target.
    before, _, help_and_rest = all_pending.content.partition(
        b"<template data-vr-documentation-source>"
    )
    _, _, after = help_and_rest.partition(b"</template>")
    assert b"Past limit" not in before + after
    row = before.split(b"<tbody>", 1)[1].split(b"</tr>", 1)[0]
    assert case.number.encode() in row and b"Pending</span>" in row
    lab.oral_authorization_limit_days = 5
    lab.save()
    item = dashboard(client, accessioner)[LATE]
    check_figure(client, item, 0, 0, None)
    assert item["setting"] == "5 days"
    lab.oral_authorization_limit_days = None
    lab.save()
    stale = client.get(item["url"])
    assert b"These filters cannot be applied" in stale.content
    assert "limit" in stale.context["filter_form"].errors
    assert stale.context["page_obj"].paginator.count == 0
    assert page(client, url).paginator.count == 1


@pytest.mark.parametrize("month,day", [(3, 11), (11, 4)])
def test_late_uses_calendar_dates_across_both_clock_changes(
    client, settings, month, day, accessioner, accession_args, urgent
):
    settings.TIME_ZONE = "America/New_York"
    Lab.objects.create(name="Example Laboratory", oral_authorization_limit_days=1)
    now = datetime(2024, month, day, 0, 1, tzinfo=laboratory_zone())
    boundary = (now - timedelta(days=1)).replace(minute=0)
    before = boundary - timedelta(seconds=1)
    for at in (boundary, before):
        case = accession_case(
            actor=accessioner,
            **accession_args(
                received_at=at,
                collected_on=at.date(),
                **({"priority": urgent} if at == before else {}),
            ),
        )
        oral(accessioner, case, requested_at=at - timedelta(days=8))
    # The active thread has already crossed midnight at both receipts.
    clock = SimpleNamespace(
        now=lambda: now.astimezone(UTC), localtime=timezone.localtime, override=timezone.override
    )
    with (
        timezone.override("Asia/Tokyo"),
        patch("core.views.timezone", clock),
        patch("requisitions.queue_views.timezone", clock),
    ):
        late = dashboard(client, accessioner)[LATE]
        rows = check_figure(client, late, 1, 1, before)
        assert rows[0]["case_pk"] == case.pk
        full = client.get(reverse(ROUTES[2]))
        assert [(r["age"], r["late"]) for r in full.context["page_obj"]] == [(2, True), (1, False)]
        assert before.strftime("%Y-%m-%d %H:%M") in full.content.decode()
        assert (before - timedelta(days=8)).strftime("%Y-%m-%d %H:%M") in full.content.decode()


def test_signed_follow_up_last_withdrawal_and_cancelled_history(
    client, accessioner, supervisor, signer, renderer, drafted, another_case, reason, lab
):
    lab.oral_authorization_limit_days = 1
    lab.save()
    issue = raised(accessioner, drafted, reason, holding=False)
    request = oral(accessioner, drafted)
    sign(signer, drafted)
    raised(accessioner, another_case, reason)
    oral(accessioner, another_case)
    cancel_case(actor=supervisor, case_id=another_case.pk, reason="Withdrawn.")
    check_figure(client, dashboard(client, accessioner)[OPEN], 1, 0, issue.raised_at)
    url = reverse(ROUTES[2])
    assert [r["case_pk"] for r in page(client, url)] == [drafted.pk]
    check_figure(client, dashboard(client, supervisor)[HOLDS], 0, 0, None)
    args = authorizing(supervisor, request)
    args["files"] *= 2
    first, last = services.attach_authorization(**args)
    assert page(client, url).paginator.count == 0
    withdraw_attachment(**withdrawing(supervisor, request, first, reason="Wrong page."))
    assert page(client, url).paginator.count == 0
    withdraw_attachment(**withdrawing(supervisor, request, last, reason="Wrong page."))
    assert [r["case_pk"] for r in page(client, url)] == [drafted.pk]
    later = drafted.received_at + timedelta(days=5)
    clock = SimpleNamespace(
        now=lambda: later, localtime=timezone.localtime, override=timezone.override
    )
    with patch("core.views.timezone", clock), patch("requisitions.queue_views.timezone", clock):
        check_figure(client, dashboard(client, accessioner)[LATE], 1, 0, drafted.received_at)


def test_staff_scope_is_independent_of_the_link_or_the_patient_capability(
    client, make_user, clinic, accessioner, supervisor, case, reason
):
    raised(accessioner, case, reason)
    oral(accessioner, case)
    urls = [reverse(name) for name in ROUTES]
    for user in (accessioner, supervisor, make_user("queue-admin", "admin")):
        client.force_login(user)
        for url in urls:
            assert page(client, url).paginator.count == 1
            invalid = client.get(url, {"ahead": "invalid"})
            assert b"These filters cannot be applied" in invalid.content
            assert invalid.context["page_obj"].paginator.count == 0
            assert b"Clear filters" in client.get(url, {"q": "absent"}).content
    accessioner.groups.clear()
    for user in (
        accessioner,
        make_user("portal-reader", client=clinic),
        *(
            make_user(f"denied-{role}", role, grant=True)
            for role in ROLES
            if role not in {"client_services", "supervisor", "admin"}
        ),
    ):
        client.force_login(user)
        for url in urls:
            response = client.get(url, {"ahead": "yes"})
            assert response.status_code == 403
            assert (
                "no-store" in response["Cache-Control"]
                and case.number not in response.content.decode()
            )
    client.logout()
    assert all(client.get(url).status_code == 302 for url in urls)


def test_an_unavailable_count_does_not_expose_content_or_break_another_section(
    client, accessioner, caplog
):
    Lab.objects.create(name="Example Laboratory", oral_authorization_limit_days=1)
    client.force_login(accessioner)
    with patch("requisitions.selectors.oral_requests", side_effect=DatabaseError("private detail")):
        response = client.get(reverse("dashboard"))
    work, risk = response.context["sections"]
    assert not work["failed"] and risk["failed"] and not risk["figures"]
    assert b"Not calculated" in response.content and b"Open deficiencies" in response.content
    assert LATE in caplog.text and "private detail" not in caplog.text


def test_one_aggregate_per_figure_and_fixed_queries_for_pages_of_one_and_forty(
    client, accessioner, supervisor, accession_args, reason
):
    lab = Lab.objects.create(name="Example Laboratory", oral_authorization_limit_days=1)
    at = timezone.now() - timedelta(days=5)

    def add():
        case = accession_case(
            actor=accessioner,
            **accession_args(received_at=at, collected_on=laboratory_date(at)),
        )
        raised(accessioner, case, reason)
        oral(accessioner, case)

    def queries(count):
        results = {}
        for user, keys in ((accessioner, (OPEN, LATE)), (supervisor, (HOLDS,))):
            figures = dashboard(client, user)
            with CaptureQueriesContext(connection) as captured:
                assert client.get(reverse("dashboard")).status_code == 200
            results[user.username] = len(captured)
            for key in keys:
                url = figures[key]["url"]
                with CaptureQueriesContext(connection) as captured:
                    records = page(client, url)
                results[key] = len(captured)
                assert records.paginator.count == figures[key]["count"] == count
                assert len(records) == min(count, 25)
                if count > 25:
                    assert (
                        len(page(client, url + ("&" if "?" in url else "?") + "page=2"))
                        == count - 25
                    )
                definition = next(f for f in dashboards.figures() if f.key == key)
                reading = dashboards.Reading(user, frozenset(), timezone.now(), lab)
                with CaptureQueriesContext(connection) as totals:
                    assert dashboards.measure(definition, reading)["count"] == count
                assert len([q for q in totals if "COUNT(" in q["sql"]]) == 1
        return results

    add()
    single = queries(1)
    for _ in range(39):
        add()
    assert queries(40) == single
