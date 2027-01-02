"""Send-outs that wait for a report: the states, the limit, the list and the dashboard figure."""

import uuid
from contextlib import contextmanager
from datetime import datetime, time, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.days import laboratory_date, laboratory_zone
from catalog.models import Priority
from core.models import Lab
from emergency.tests.test_case_moves_and_cancellations import cancel as cancel_case
from emergency.tests.test_case_moves_and_cancellations import move as move_patient
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from referrals import dispatch, returns, sources, stopping, waiting
from referrals.models import Dispatch, DispatchRevision
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, decision, scanning
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside
from .test_sources import NUMBER, SECOND, action, intake
from .test_sources import sent as sent

pytestmark = pytest.mark.django_db
LIST = reverse("referrals:dispatch-list")
FIGURE = "send_out_reports_past_limit"


@pytest.fixture
def lab():
    return Lab.objects.create(name="Example Laboratory", send_out_report_limit_days=7)


@pytest.fixture
def received():
    """The case came a month ago, so a date sent can be corrected to an earlier day."""
    return timezone.now() - timedelta(days=30)


@contextmanager
def at(monkeypatch, day, clock=time(12)):
    """The laboratory's pages at `clock` on `day`, in its own time zone."""
    moment = datetime.combine(day, clock, tzinfo=laboratory_zone())
    with monkeypatch.context() as patch:
        patch.setattr(timezone, "now", lambda: moment)
        yield


def stop(user, sent, **changes):
    page = waiting.wait_of(user, sent.case_id, sent.pk, timezone.now(), None)
    return (
        dict(
            actor=user,
            case_id=sent.case_id,
            dispatch_id=sent.pk,
            token=page.stop_token,
            reason="No replacement will come.",
        )
        | changes
    )


def state(user, sent):
    row = waiting.send_outs(user).get(dispatch=sent)
    shown = waiting.wait_of(user, sent.case_id, sent.pk, timezone.now(), None).report
    assert shown.state == row.report_state
    return shown.state.label, shown.withdrawn


def listed(client, **params):
    page = client.get(LIST, params)
    assert page.status_code == 200
    return [row["dispatch_id"] for row in page.context["page_obj"]]


def figure(client):
    home = client.get(reverse("dashboard"))
    return {row["key"]: row for row in home.context["figures"]}.get(FIGURE)


def test_a_report_state_follows_the_latest_original(sent, supervisor, viewer_accessioner):
    assert state(supervisor, sent) == ("Waiting", False)
    sources.upload(**intake(viewer_accessioner, sent))
    assert state(supervisor, sent) == ("Received", False)
    sources.upload(**intake(viewer_accessioner, sent, SECOND))
    assert state(supervisor, sent) == ("Received", False)
    # Withdrawing the earlier one changes nothing, and it is not current again after the latest.
    sources.withdraw(**action(supervisor, sent, index=1))
    assert state(supervisor, sent) == ("Received", False)
    sources.withdraw(**action(supervisor, sent))
    assert state(supervisor, sent) == ("Waiting", True)


def test_an_earlier_original_behind_a_withdrawn_one_is_not_current(sent, supervisor):
    sources.upload(**intake(supervisor, sent))
    sources.upload(**intake(supervisor, sent, SECOND))
    sources.withdraw(**action(supervisor, sent))
    assert state(supervisor, sent) == ("Waiting", True)


def test_an_original_that_needs_review_after_a_patient_move_still_counts(
    sent, supervisor, other_patient
):
    sources.upload(**intake(supervisor, sent))
    move_patient(supervisor, sent.case_id, other_patient)
    assert state(supervisor, sent) == ("Received", False)


def test_returned_material_changes_nothing_and_a_cancelled_request_keeps_its_item_out(
    sent, supervisor, inside
):
    dispatch.cancel(**decision(supervisor, sent, "cancel"))
    row = waiting.send_outs(supervisor).get()
    assert state(supervisor, sent) == ("No longer expected", False) and row.out_count == 1
    returns.scan(**scanning(supervisor, sent, inside))
    row = waiting.send_outs(supervisor).get()
    assert state(supervisor, sent) == ("No longer expected", False) and row.out_count == 0


def test_a_send_out_with_everything_back_still_waits(sent, supervisor, inside):
    returns.scan(**scanning(supervisor, sent, inside))
    assert state(supervisor, sent) == ("Waiting", False)
    assert waiting.send_outs(supervisor).get().out_count == 0


def test_a_voided_send_out_is_no_longer_expected(sent, supervisor):
    dispatch.void(**decision(supervisor, sent, "void"))
    assert state(supervisor, sent) == ("No longer expected", False)
    assert waiting.send_outs(supervisor).get().out_count == 0


@pytest.mark.parametrize("original", ["none", "current", "withdrawn"])
def test_a_cancelled_case(sent, supervisor, accessioner, inside, original):
    if original != "none":
        sources.upload(**intake(supervisor, sent))
    if original == "withdrawn":
        sources.withdraw(**action(supervisor, sent))
    returns.scan(**scanning(supervisor, sent, inside))
    cancel_case(accessioner, sent.case_id)
    expected = "Received" if original == "current" else "No longer expected"
    assert state(supervisor, sent) == (expected, False)


def test_the_last_day_of_the_limit_is_not_late_and_the_next_is(
    sent, supervisor, accessioner, client, lab, monkeypatch
):
    day = sent.revisions.get().sent_on
    for after, clock, late in (
        (7, time(0, 0), False),
        (7, time(23, 59, 59), False),
        (8, time(0, 0), True),
    ):
        with at(monkeypatch, day + timedelta(days=after), clock):
            client.force_login(accessioner)
            (row,) = client.get(LIST).context["page_obj"]
            assert (row["report"].days, row["report"].late) == (after, late)
            assert figure(client)["count"] == len(listed(client, limit="over")) == int(late)
            page = client.get(reverse("referrals:dispatch-detail", args=[sent.case_id, sent.pk]))
            assert page.context["wait"].report == row["report"]
            assert 'name="limit"' in client.get(LIST).content.decode()
            for response in (page, client.get(LIST)):
                text = response.content.decode()
                assert f"{after} days</span>" in text and ("Past limit</span>" in text) == late


def test_a_corrected_date_sent_moves_the_wait(sent, supervisor, accessioner, client, lab):
    client.force_login(accessioner)
    assert figure(client)["count"] == 0
    today = laboratory_date(timezone.now())
    for days in (7, 8):
        corrected = today - timedelta(days=days)
        dispatch.correct(**correction(supervisor, sent, sent_on=corrected, test=f"Study {days}"))
        (row,) = client.get(LIST).context["page_obj"]
        assert (row["sent_on"], row["test"], row["report"].days) == (
            corrected,
            f"Study {days}",
            days,
        )
        assert figure(client)["count"] == int(days > 7)


def test_without_a_limit_nothing_is_late_and_the_filter_is_not_offered(
    sent, accessioner, client, lab, monkeypatch
):
    Lab.objects.update(send_out_report_limit_days=None)
    with at(monkeypatch, sent.revisions.get().sent_on + timedelta(days=400)):
        client.force_login(accessioner)
        home = client.get(reverse("dashboard"))
        assert FIGURE not in {row["key"] for row in home.context["figures"]}
        assert "Days before a send-out report counts as late" in home.content.decode()
        page = client.get(LIST)
        (row,) = page.context["page_obj"]
        assert row["report"].days == 400 and not row["report"].late
        assert 'name="limit"' not in page.content.decode()
        refused = client.get(LIST, {"limit": "over"})
    assert not refused.context["page_obj"].paginator.count
    assert "has not set a limit for send-out reports" in refused.content.decode()


def test_every_staff_role_reads_the_list_without_the_patient(
    sent, supervisor, make_user, clinic, client, patient, lab
):
    sources.upload(**intake(supervisor, sent))
    client.force_login(make_user("outside-list", client=clinic))
    assert client.get(LIST).status_code == 403
    for role in ("billing", "pathologist", "cytotechnologist", "client_services", "admin"):
        client.force_login(make_user(f"list-{role}", role))
        with CaptureQueriesContext(connection) as queries:
            page = client.get(LIST)
        text = page.content.decode()
        assert page.status_code == 200 and f"{sent.case.number}-SEND-1" in text
        assert ">Send-outs<" in client.get(reverse("dashboard")).content.decode()
        for private in (patient.family_name, NUMBER.strip(), "original.pdf"):
            assert private not in text
        sql = " ".join(query["sql"] for query in queries)
        assert "report_number" not in sql and "patients_patient" not in sql


@pytest.fixture
def copies(sent):
    """More send-outs like `sent`, on its case, written directly: (days before it, action)."""

    def make(*rows):
        first, made = sent.revisions.get(), []
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            for position, (days, closed) in enumerate(rows, Dispatch.objects.count() + 1):
                copy = Dispatch.objects.create(
                    case_id=sent.case_id,
                    sequence=position,
                    laboratory_revision_id=sent.laboratory_revision_id,
                    item_count=1,
                )
                values = {
                    f.attname: getattr(first, f.attname)
                    for f in DispatchRevision._meta.concrete_fields
                    if f.attname not in ("id", "submission_id", "dispatch_id", "sent_on")
                }
                values["sent_on"] = first.sent_on - timedelta(days=days)
                steps = [{}]
                if closed:
                    steps.append({"sequence": 2, "action": closed, "reason": "Synthetic."})
                for step in steps:
                    DispatchRevision.objects.create(
                        dispatch=copy, submission_id=uuid.uuid4(), **(values | step)
                    )
                made.append(copy.pk)
            cursor.execute("SET LOCAL session_replication_role = origin")
        return made

    return make


def test_the_waiting_ones_come_first_and_the_filters_narrow_them(
    sent, copies, accessioner, client, lab
):
    old, closed_old, newer, closed_new, edge = copies(
        (20, None), (30, "cancelled"), (9, None), (2, "voided"), (7, None)
    )
    client.force_login(accessioner)
    assert listed(client) == [old, newer, edge, sent.pk, closed_new, closed_old]
    assert listed(client, limit="over") == [old, newer]
    assert figure(client)["count"] == 2
    assert figure(client)["url"] == f"{LIST}?limit=over"
    assert listed(client, report="closed") == [closed_new, closed_old]
    assert listed(client, report="received") == []
    assert listed(client, out="some") == [sent.pk]
    assert listed(client, out="none") == [old, newer, edge, closed_new, closed_old]
    day = sent.revisions.get().sent_on
    span = {"sent_from": day - timedelta(days=9), "sent_to": day - timedelta(days=7)}
    assert listed(client, **span) == [newer, edge]
    place = sent.laboratory_revision.laboratory_id
    assert len(listed(client, destination=place)) == 6
    assert listed(client, destination=place + 1000) == []
    assert listed(client, q=f"{sent.case.number}-SEND-3") == [closed_old]
    assert listed(client, report="waiting", limit="over", out="none") == [old, newer]
    assert listed(client, sort="-report") == [closed_old, closed_new, sent.pk, edge, newer, old]


def test_the_count_ahead_of_the_default_priority_opens_the_same_send_outs(
    sent, copies, accessioner, client, lab
):
    copies((20, None), (30, "cancelled"), (9, None))
    default = Priority.objects.get(is_default=True)
    client.force_login(accessioner)
    for shift, expected in ((1, 0), (-1, 2)):
        priority = Priority.objects.create(
            code=f"X{shift + 1}", name=f"Example {shift}", position=default.position + shift
        )
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL session_replication_role = replica")
            type(sent.case).objects.filter(pk=sent.case_id).update(priority=priority)
            cursor.execute("SET LOCAL session_replication_role = origin")
        item = figure(client)
        assert (item["count"], item["ahead"]) == (2, expected)
        assert len(listed(client, limit="over", ahead="yes")) == expected


def test_the_list_runs_the_same_queries_with_one_send_out_and_forty(
    sent, copies, accessioner, client, lab
):
    client.force_login(accessioner)
    client.get(LIST, {"per_page": 100})  # saves the page size

    def count():
        with CaptureQueriesContext(connection) as queries:
            shown = len(listed(client, per_page=100))
        return shown, len(queries)

    one, before = count()
    copies(*((day, None) for day in range(39)))
    forty, after = count()
    assert (one, forty) == (1, 40) and after == before


def test_stopping_the_wait_ends_it_until_a_later_original_is_withdrawn(sent, supervisor):
    sources.upload(**intake(supervisor, sent))
    sources.withdraw(**action(supervisor, sent))
    stopping.stop_waiting(**stop(supervisor, sent))
    assert state(supervisor, sent) == ("No longer expected", False)
    sources.upload(**intake(supervisor, sent, SECOND))
    assert state(supervisor, sent) == ("Received", False)
    sources.withdraw(**action(supervisor, sent))
    assert state(supervisor, sent) == ("Waiting", True)
    stopping.stop_waiting(**stop(supervisor, sent))
    assert state(supervisor, sent) == ("No longer expected", False)


def test_withdrawing_an_earlier_original_after_the_stop_changes_nothing(sent, supervisor):
    sources.upload(**intake(supervisor, sent))
    sources.upload(**intake(supervisor, sent, SECOND))
    sources.withdraw(**action(supervisor, sent))
    stopping.stop_waiting(**stop(supervisor, sent))
    sources.withdraw(**action(supervisor, sent, index=1))
    assert state(supervisor, sent) == ("No longer expected", False)
