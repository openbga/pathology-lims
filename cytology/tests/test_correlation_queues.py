"""The dashboard and Open queue match for the current scoped pairs."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import ROLES, SUPERVISE_CYTOLOGY_CAPABILITY
from cases.days import day_start, laboratory_date
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from catalog.models import Priority
from core.dashboards import WORK, figures_for
from core.models import AccessRecord
from cytology.correlation import record_review
from cytology.correlation_selectors import review
from cytology.models import CorrelationKind
from histology.tests.conftest import he as he
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.gynecology_helpers import supervise

from .correlation_helpers import correlation_cases as correlation_cases

pytestmark = pytest.mark.django_db

KEY = "correlation_reviews_open"
LABEL = "Correlations and look-back reviews open"
QUEUE = "cytology:correlation"


def dashboard(client):
    response = client.get(reverse("dashboard"))
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert not response.context["failed"]
    assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()
    return response


def figure(response):
    return next((item for item in response.context["figures"] if item["key"] == KEY), None)


def queue_pairs(client, address, expected):
    response = client.get(address)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()
    page = response.context["page_obj"]
    assert page.paginator.count == len(expected)
    assert {(row["trigger_id"], row["peer_id"], row["kind"]) for row in page} == {
        (trigger.pk, peer.pk, kind) for trigger, peer, kind in expected
    }
    return response


def check_figure(client, expected=(), *, ahead=(), demonstration=0):
    response = dashboard(client)
    count = figure(response)
    assert count is not None
    assert count["label"] == LABEL
    assert count["area"] == "cytology_supervision"
    assert count["count"] == len(expected)
    assert count["oldest_word"] == "signed"
    assert count["oldest_at"] == min((item[0].signed_at for item in expected), default=None)
    assert count["demonstration"] == demonstration
    assert count["ahead"] == len(ahead)
    assert count["url"] == reverse(QUEUE, query={"queue": "open"})
    assert count["ahead_url"] == reverse(QUEUE, query={"queue": "open", "ahead": "yes"})
    work = queue_pairs(client, count["url"], expected)
    queue_pairs(client, count["ahead_url"], ahead)
    return response, work


def agree(signer, trigger, peer):
    row = review(signer, trigger.pk, peer.pk)
    return record_review(
        actor=signer,
        trigger_id=trigger.pk,
        peer_id=peer.pk,
        evidence=row.evidence,
        outcome="agreement",
        cause="Private synthetic comparison note.",
    )


def test_registered_for_every_staff_role():
    for role in ROLES:
        (item,) = [item for item in figures_for(role) if item.key == KEY]
        assert (item.label, item.section, item.area) == (LABEL, WORK, "cytology_supervision")


@pytest.mark.parametrize("role", ["admin", "billing"])
def test_visibility_requires_a_live_staff_grant(client, make_user, clinic, role):
    account = make_user(f"correlation-{role}", role)
    queue_url = reverse(QUEUE)
    client.force_login(account)
    assert figure(dashboard(client)) is None
    assert client.get(queue_url).status_code == 403

    supervise(account)
    check_figure(client)
    permission = account.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    CapabilityEnd.objects.create(
        user=account, permission=permission, ends_at=timezone.now() - timedelta(seconds=1)
    )
    assert figure(dashboard(client)) is None
    assert client.get(queue_url).status_code == 403
    portal = supervise(make_user("correlation-client", client=clinic))
    client.force_login(portal)
    assert client.get(reverse("dashboard")).url == reverse("portal:home")
    assert client.get(queue_url).status_code == 403


def test_counts_late_peers_both_kinds_trigger_priority_and_current_versions(
    client, correlation_cases, duplicate, patient, routine, signer
):
    urgent = Priority.objects.create(code="RUSH", name="Rush", position=1)
    trigger = correlation_cases.flagged(priority=urgent)
    client.force_login(signer)
    check_figure(client)
    all_rows = client.get(reverse(QUEUE, query={"queue": "all"})).context["page_obj"]
    assert [row["trigger_id"] for row in all_rows] == [trigger.pk]

    histology = correlation_cases.surgery(demonstration=True)
    previous = correlation_cases.negative()
    later = correlation_cases.flagged(patient=duplicate, demonstration=True)
    other_histology = correlation_cases.surgery(patient=duplicate, priority=urgent)
    first = (trigger, histology, CorrelationKind.HISTOLOGY)
    second = (trigger, previous, CorrelationKind.LOOKBACK)
    third = (later, other_histology, CorrelationKind.HISTOLOGY)
    page, listed = check_figure(
        client, [first, second, third], ahead=[first, second], demonstration=2
    )
    assert figure(page)["oldest_at"] < histology.signed_at
    for value in (patient.number, patient.family_name, correlation_cases.flagged_choice.wording):
        assert value.encode() not in page.content
        assert value.encode() not in listed.content

    queue_pairs(client, reverse(QUEUE, query={"priority": routine.pk}), [third])
    queue_pairs(client, reverse(QUEUE, query={"q": previous.report.case.number.lower()}), [second])
    agree(signer, trigger, histology)
    _, listed = check_figure(client, [second, third], ahead=[second], demonstration=1)
    assert b"Private synthetic comparison note." not in listed.content

    amended = amendment(
        signer,
        trigger.report.case,
        trigger,
        values=(("gynecology:interpretation", str(correlation_cases.negative_choice.pk)),),
    )
    check_figure(client, [third], demonstration=1)
    assert not review(signer, trigger.pk, histology.pk).current
    restored = amendment(
        signer,
        trigger.report.case,
        amended,
        values=(("gynecology:interpretation", str(correlation_cases.flagged_choice.pk)),),
    )
    reopened = [
        (restored, histology, CorrelationKind.HISTOLOGY),
        (restored, previous, CorrelationKind.LOOKBACK),
    ]
    check_figure(client, [third, *reopened], ahead=reopened, demonstration=2)


def test_merge_adds_only_scoped_history_to_the_count(
    client, correlation_cases, duplicate, patient, signer, supervisor
):
    trigger = correlation_cases.flagged()
    other = correlation_cases.surgery(patient=duplicate)
    client.force_login(signer)
    check_figure(client)
    merge(supervisor, patient, duplicate)
    check_figure(client, [(trigger, other, CorrelationKind.HISTOLOGY)])
    agree(signer, trigger, other)
    check_figure(client)


def test_lookback_includes_local_lower_bound_and_excludes_trigger_signing(
    client, correlation_cases, signer
):
    trigger = correlation_cases.flagged()
    day = laboratory_date(trigger.signed_at)
    date_lower = day.replace(
        year=day.year - 5, day=28 if (day.month, day.day) == (2, 29) else day.day
    )
    start = day_start(date_lower)
    edge = timedelta(microseconds=1)

    def at(received):
        return correlation_cases.negative(
            received_at=received, collected_on=laboratory_date(received)
        )

    at(start - edge)
    lower = at(start)
    upper = at(trigger.signed_at - edge)
    at(trigger.signed_at)
    client.force_login(signer)
    check_figure(
        client,
        [(trigger, version, CorrelationKind.LOOKBACK) for version in (lower, upper)],
    )


def test_queries_stay_constant_for_one_and_forty_open_pairs(
    client, correlation_cases, settings, signer
):
    # Prepare signed examples in one minute while retaining each password confirmation.
    settings.ACCOUNT_RATE_LIMITS = {"reauthenticate": "60/m/user"}
    correlation_cases.flagged()
    client.force_login(signer)
    home = reverse("dashboard")
    queue_url = reverse(QUEUE, query={"queue": "open"})

    def read(address):
        with CaptureQueriesContext(connection) as query:
            response = client.get(address)
        assert response.status_code == 200
        assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()
        return response, [item["sql"] for item in query.captured_queries]

    def verify(total):
        client.get(home)
        client.get(queue_url)
        page, dashboard_sql = read(home)
        work, list_sql = read(queue_url)
        rows = work.context["page_obj"]
        assert figure(page)["count"] == rows.paginator.count == total
        assert len(rows) == min(25, total)
        (aggregate,) = [sql for sql in dashboard_sql if "cytology_correlation_rows" in sql]
        assert "COUNT(" in aggregate and "MIN(" in aggregate
        assert len([sql for sql in list_sql if "cytology_correlation_rows" in sql]) == 2
        return len(dashboard_sql), len(list_sql)

    correlation_cases.surgery()
    one = verify(1)
    for _ in range(39):
        correlation_cases.surgery()
    assert verify(40) == one
