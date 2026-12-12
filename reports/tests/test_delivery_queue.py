"""The manual-delivery worklist and the dashboard count that opens it."""

import secrets
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from cases.seed import demo_cases
from catalog.models import Priority
from histology.tests.helpers import accession_case
from reports import copies, delivery
from reports.delivery_queue import TITLE
from reports.models import CopyRecipient, ManualDelivery, ReportDestination, ReportVersion
from reports.seed import EXAMPLE
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_delivery import add, recording, withdrawal
from reports.tests.test_delivery import link as link
from reports.tests.test_delivery import mixed as mixed

pytestmark = pytest.mark.django_db
FIGURE = "report_versions_not_delivered"


def figure(response):
    return next(item for item in response.context["figures"] if item["key"] == FIGURE)


def listed(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.context["page_obj"]


def test_the_queue_authorizes_its_own_reads(
    client, accessioner, supervisor, billing, make_user, clinic
):
    url = reverse("reports:undelivered")
    assert client.get(url).status_code == 302
    for user in (billing, make_user("portal", client=clinic)):
        client.force_login(user)
        assert client.get(url).status_code == 403
    for user in (accessioner, supervisor):
        client.force_login(user)
        response = client.get(url)
        assert response.status_code == 200 and "no-store" in response.headers["Cache-Control"]
        assert response.context["page_title"] == TITLE
        assert b"No report versions awaiting delivery" in response.content
        assert client.post(url).status_code == 405
    assert not any(
        row["key"] == FIGURE for row in client.get(reverse("dashboard")).context["figures"]
    )
    client.force_login(accessioner)
    accessioner.groups.clear()
    assert client.get(url).status_code == 403


def test_partial_correction_and_void_keep_the_figure_and_list_in_step(client, accessioner, mixed):
    version, _, print_copy, fax_copy = mixed
    client.force_login(accessioner)

    def waiting(expected):
        queue = figure(client.get(reverse("dashboard")))
        assert queue["count"] == expected
        assert queue["oldest_at"] == (version.signed_at if expected else None)
        page = listed(client, queue["url"])
        assert page.paginator.count == expected
        if expected:
            assert [row["number"] for row in page] == [version.number]

    waiting(1)
    delivery.record_delivery(**recording(accessioner, version, print_copy))
    waiting(1)
    fax = delivery.record_delivery(**recording(accessioner, version, fax_copy))
    waiting(0)
    current = delivery.record_delivery(
        **(recording(accessioner, version, fax_copy) | {"endpoint": "Synthetic fax line 555-0151"}),
        supersedes_id=fax.pk,
        reason="Correct the recorded fax line.",
    )
    waiting(0)
    request = recording(accessioner, version, fax_copy)
    delivery.void_delivery(
        actor=accessioner,
        version_id=version.pk,
        destination_id=fax_copy.pk,
        seen=request["seen"],
        supersedes_id=current.pk,
        reason="The delivery confirmation was entered in error.",
    )
    waiting(1)


def test_dashboard_opens_the_same_count_with_one_or_forty_versions(
    client, accessioner, accession_args, signer, link, routine, patient
):
    urgent = Priority.objects.create(code="URGENT", name="Urgent", position=routine.position - 1)
    oldest = timezone.now() - timedelta(minutes=5)

    def issue(methods, *, at=None, **case_fields):
        case = accession_case(actor=accessioner, **accession_args(**case_fields))
        for method in methods:
            add(accessioner, case, link, method)
        # A complete synthetic version keeps the query-count test independent of PDF render time.
        version_id, _ = insert_version(case, signer, at=at or timezone.now())
        insert_file(version_id)
        copies.freeze(ReportVersion(pk=version_id), copies.for_signing(case.pk))
        return f"{case.number}-R1"

    first = issue(("print", "fax"), at=oldest, priority=urgent, demonstration=True)
    portal = issue(("portal",), priority=urgent)
    client.force_login(accessioner)
    dashboard = reverse("dashboard")
    client.get(dashboard)

    def measure(expected):
        with CaptureQueriesContext(connection) as dashboard_queries:
            pending = figure(client.get(dashboard))
        assert pending["count"] == expected
        assert pending["oldest_at"] == oldest
        assert pending["ahead"] == pending["demonstration"] == 1
        with CaptureQueriesContext(connection) as list_queries:
            page = listed(client, pending["url"])
        assert page.paginator.count == expected
        assert len(page) == min(25, expected)
        assert page[0]["number"] == first and page[0]["demonstration"]
        assert list(listed(client, pending["ahead_url"])) == [page[0]]
        return len(dashboard_queries), len(list_queries)

    one = measure(1)
    for _ in range(39):
        issue(("print", "fax"))
    assert measure(40) == one

    url = reverse("reports:undelivered")
    assert listed(client, url + f"?q={first}").paginator.count == 1
    assert not listed(client, url + f"?q={portal}").paginator.count
    assert not listed(client, url + f"?q={patient.family_name}").paginator.count
    assert not listed(client, url + "?ahead=unknown").paginator.count
    response = client.get(url)
    assert b"(demonstration)" in response.content
    assert patient.family_name.encode() not in response.content
    assert link.clinician.family_name.encode() not in response.content


def test_demo_designates_manual_copies_once_without_signing_or_recording_delivery(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", secrets.token_urlsafe(24))
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    case = demo_cases([EXAMPLE])[EXAMPLE]
    recipients = CopyRecipient.objects.filter(case=case)
    assert set(recipients.values_list("method", "clinician__family_name", "site__code")) == {
        ("print", "Example-Moreno", "NORTH"),
        ("fax", "Example-Hale", None),
    }
    assert CopyRecipient.objects.count() == 2
    assert not ReportVersion.objects.exists()
    assert not ReportDestination.objects.exists()
    assert not ManualDelivery.objects.exists()
    actor = User.objects.get(username="demo_client_services")
    delivery.withdraw_copy(**withdrawal(actor, recipients.get(method="fax")))
    call_command("seed_demo", verbosity=0)
    assert recipients.count() == 2
    assert list(recipients.filter(withdrawal__isnull=True).values_list("method", flat=True)) == [
        "print"
    ]
