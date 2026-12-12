"""A portal copy follows the selected organization and site, then the exact issued version."""

from datetime import timedelta

import pytest
from django.db import connection, reset_queries
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from cases.tests import issued
from clients import portal_case_views
from clients.models import Client, ClientSite, Clinician, ClinicianAffiliation, PortalAccess
from clients.portal_cases import IN_PROGRESS, ON_HOLD, UNOPENED, portal_cases, portal_versions
from histology.tests.helpers import accession_case
from jobs.models import Notice
from patients.services import create_patient
from reports import copies
from reports.delivery import withdraw_copy
from reports.models import ReportFile, ReportVersion
from reports.tests import test_delivery
from reports.tests.conftest import *  # noqa: F403 - synthetic sign-out and case fixtures
from reports.tests.conftest import IDENTIFIER_VALUE, sign
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_delivery import add, affiliation, withdrawal
from requisitions.tests.helpers import raised

from . import test_portal_cases, test_portal_home
from .test_portal_cases import _commit_elsewhere, cases, detail, numbers, pdf, reads
from .test_portal_home import assert_home_aggregate_queries, figures, home, linked, second_report
from .test_portal_patient_interface import name_read, response_reads

pytestmark = pytest.mark.django_db
link = test_delivery.link
portal = test_portal_cases.portal
hold_reason = test_portal_home.hold_reason


@pytest.fixture
def reader(make_user, link):
    account = make_user("portal-copy-reader", client=link.client)
    grant = PortalAccess.objects.create(user=account, client=link.client)
    grant.sites.add(link.site)
    return account


def another_site(link):
    site = ClientSite.objects.create(client=link.client, name="Example South")
    return ClinicianAffiliation.objects.create(
        client=link.client, site=site, clinician=link.clinician
    )


def denied(portal, item, version=None):
    urls = [detail(item)]
    if version:
        urls.append(pdf(version))
    for url in urls:
        response = portal.get(url)
        assert response.status_code == 404 and "no-store" in response["Cache-Control"]
        assert item.number.encode() not in response.content and b"%PDF" not in response.content
        assert not response_reads(response)
    response = portal.post(cases(), {"q": item.number})
    assert not numbers(response) and not response.context["q"]
    assert not response_reads(response)


def test_held_open_copy_tracks_exact_affiliation_and_other_valid_paths(
    portal, reader, link, accessioner, accession_args, supervisor, hold_reason
):
    item = accession_case(
        actor=accessioner,
        **accession_args(submitter_reference="ORDER-PRIVATE", demonstration=True),
    )
    problem = raised(accessioner, item, hold_reason, note="Private intake follow-up.")
    sibling = another_site(link)
    other = add(accessioner, item, sibling)
    for method in ("print", "fax"):
        add(accessioner, item, link, method)
    denied(portal, item)
    assert not any(row["count"] for row in figures(home(portal)).values())

    selected = add(accessioner, item, link)
    summary = home(portal)
    assert not response_reads(summary)
    assert hold_reason.name.encode() not in summary.content
    assert item.patient.family_name.encode() not in summary.content
    for key in ("cases-in-progress", "cases-held"):
        figure = figures(summary)[key]
        assert (figure["count"], figure["demonstration"]) == (1, 1)
        (row,) = linked(portal, figure)
        assert (row.number, row.status, row.reference) == (item.number, "On hold", None)
        assert row.hold_reasons == (hold_reason.name,)
    response = portal.get(detail(item))
    assert b"Portal copy" in response.content and b"Contact the laboratory." in response.content
    assert (
        b"Demonstration record" in response.content and b"No signed report yet" in response.content
    )
    for hidden in (
        item.submitter_reference,
        problem.note,
        item.client.name,
        link.clinician.family_name,
    ):
        assert hidden.encode() not in response.content
    assert response_reads(response) == [
        name_read(reader, item),
        (reader.pk, "client", "record", "cases.case", str(item.pk)),
    ]
    assert reads(reader).get(kind="record").patient_at_read_id == item.patient_id
    for queue in ("", IN_PROGRESS, ON_HOLD, UNOPENED):
        refused = portal.post(cases(), {"q": item.submitter_reference, "queue": queue})
        assert not numbers(refused) and not refused.context["q"]
        assert item.submitter_reference.encode() not in refused.content and not response_reads(
            refused
        )

    ended = affiliation(supervisor, link, False)
    denied(portal, item)
    affiliation(supervisor, ended, True)
    denied(portal, item)
    assert not any(row["count"] for row in figures(home(portal)).values())
    # A current grant to the separately designated sibling site still works.
    reader.portal_access.sites.add(sibling.site)
    withdraw_copy(**withdrawal(accessioner, selected))
    assert numbers(portal.get(cases())) == [item.number]
    withdraw_copy(**withdrawal(accessioner, other))
    denied(portal, item)


def test_moving_back_does_not_revive_a_copy_and_cancellation_hides_a_new_one(
    portal, link, accessioner, supervisor, female, case
):
    add(accessioner, case, link)
    assert numbers(portal.get(cases())) == [case.number]
    other = create_patient(actor=supervisor, sex=female, family_name="ZzDifferent")
    for patient_id in (other.pk, case.patient_id):
        issued.move_case(
            actor=supervisor, case_id=case.pk, to_patient=patient_id, reason="Correct the file."
        )
        denied(portal, case)
    add(accessioner, case, link)
    assert numbers(portal.get(cases())) == [case.number]
    issued.cancel_case(actor=accessioner, case_id=case.pk, reason="Duplicate requisition.")
    denied(portal, case)


def test_same_organization_needs_ordering_site_for_reference_in_both_lists(
    portal, reader, link, accessioner, accession_args, assistant, supervisor, signer, renderer, lab
):
    sibling = another_site(link)

    def shared(reference, **order):
        item = accession_case(
            actor=accessioner, **accession_args(submitter_reference=reference, **order)
        )
        recipient = add(accessioner, item, link)
        second_report(item, assistant, supervisor, signer)
        return item, recipient

    foreign, _ = shared("Z-PRIVATE")
    local, recipient = shared("A-PRIVATE", client=link.client, site=sibling.site)
    ordered, _ = shared("M-PUBLIC", client=link.client, site=link.site)
    assert figures(home(portal))["new-reports"]["count"] == 3

    def search(queue, **fields):
        return portal.post(cases(), {"queue": queue, **fields})

    for queue in ("", UNOPENED):
        # Both private references tie, in primary key order, in both directions.
        for sort, expected in (
            ("reference", [ordered, foreign, local]),
            ("-reference", [foreign, local, ordered]),
        ):
            response = search(queue, sort=sort, q=local.patient.given_names)
            assert numbers(response) == [item.number for item in expected]
            assert b"-PRIVATE" not in response.content
            assert [row.reference for row in response.context["page_obj"]] == [
                "M-PUBLIC" if item == ordered else None for item in expected
            ]
        for item in (foreign, local):
            refused = search(queue, q=item.submitter_reference)
            assert not numbers(refused) and not refused.context["q"]
            assert b"-PRIVATE" not in refused.content and not response_reads(refused)
        assert numbers(search(queue, q="m-public")) == [ordered.number]
    assert portal.get(detail(local)).context["case"].copy_only
    ordered_page = portal.get(detail(ordered))
    assert not ordered_page.context["case"].copy_only and b"M-PUBLIC" in ordered_page.content

    reader.portal_access.sites.add(sibling.site)
    withdraw_copy(**withdrawal(accessioner, recipient))
    assert numbers(portal.post(cases(), {"q": "A-PRIVATE"})) == [local.number]
    response = portal.get(detail(local))
    assert b"A-PRIVATE" in response.content and response.context["case"].reference == "A-PRIVATE"
    reader.portal_access.sites.remove(sibling.site)
    denied(portal, local)


def test_only_whole_grant_matches_site_less_copy_before_and_after_signing(
    portal, reader, link, accessioner, drafted, signer, renderer
):
    whole = ClinicianAffiliation.objects.create(client=link.client, clinician=link.clinician)
    add(accessioner, drafted, whole)
    grant = reader.portal_access
    denied(portal, drafted)
    grant.whole_organization = True
    grant.save(update_fields=["whole_organization"])
    assert numbers(portal.get(cases())) == [drafted.number]
    version = sign(signer, drafted)
    assert portal.get(pdf(version)).status_code == 200
    grant.whole_organization = False
    grant.save(update_fields=["whole_organization"])
    denied(portal, drafted, version)


def test_signed_copy_uses_frozen_paths_and_current_grant_until_last_withdrawal(
    portal, reader, link, accessioner, supervisor, drafted, signer, identified, renderer, make_user
):
    second = ClinicianAffiliation.objects.create(
        client=link.client,
        site=link.site,
        clinician=Clinician.objects.create(family_name="ZzSecond"),
    )
    original = add(accessioner, drafted, link)
    extra = add(accessioner, drafted, second)
    version = sign(signer, drafted)
    file = ReportFile.objects.with_pdf().get(version_id=version.pk)
    queued = Notice.objects.get(recipient=reader)
    assert queued.object_id == version.pk and queued.report_client_id == link.client_id
    assert queued.reference == drafted.number and queued.data == {}
    assert figures(home(portal))["new-reports"]["count"] == 1
    affiliation(supervisor, link, False)
    withdraw_copy(**withdrawal(accessioner, extra))
    response = portal.get(reverse("portal:cases", query={"queue": UNOPENED}))
    assert numbers(response) == [drafted.number] and pdf(version).encode() in response.content
    assert response_reads(response) == [name_read(reader, drafted)]
    assert figures(home(portal))["new-reports"]["count"] == 1
    for url in [detail(drafted), pdf(version)]:
        head = portal.head(url)
        assert head.status_code == 200 and not response_reads(head)
    opened = portal.get(detail(drafted))
    assert opened.context["case"].reference is None
    assert [row["number"] for row in opened.context["versions"]] == [version.number]
    for hidden in (
        IDENTIFIER_VALUE,
        link.clinician.family_name,
        second.clinician.family_name,
        drafted.client.name,
    ):
        assert hidden.encode() not in opened.content
    assert response_reads(opened) == [
        name_read(reader, drafted),
        (reader.pk, "client", "record", "cases.case", str(drafted.pk)),
        (reader.pk, "client", "record", "reports.reportversion", str(version.pk)),
    ]
    assert figures(home(portal))["new-reports"]["count"] == 0
    downloaded = portal.get(pdf(version))
    assert downloaded.status_code == 200 and downloaded.content == bytes(file.pdf)
    assert "private" in downloaded["Cache-Control"] and "no-store" in downloaded["Cache-Control"]
    assert response_reads(downloaded) == [
        (reader.pk, "client", "file", "reports.reportversion", str(version.pk))
    ]
    assert portal.get(reverse("reports:download", args=[version.number])).status_code == 404

    grant = reader.portal_access
    grant.sites.set([another_site(link).site])
    denied(portal, drafted, version)
    grant.sites.set([link.site])
    grant.ends_at = timezone.now() - timedelta(days=1)
    grant.save(update_fields=["ends_at"])
    assert home(portal).context["work"] is None
    denied(portal, drafted, version)
    grant.ends_at = None
    grant.save(update_fields=["ends_at"])
    link.site.is_active = False
    link.site.save(update_fields=["is_active"])
    denied(portal, drafted, version)
    link.site.is_active = True
    link.site.save(update_fields=["is_active"])
    assert portal.head(pdf(version)).status_code == 200

    withdraw_copy(**withdrawal(accessioner, original))
    denied(portal, drafted, version)
    # Withdrawing a portal copy leaves the ordering organization and the issued file intact.
    ordering = make_user("portal-order-reader", client=drafted.client)
    PortalAccess.objects.create(user=ordering, client=drafted.client, whole_organization=True)
    portal.force_login(ordering)
    assert figures(home(portal))["new-reports"]["count"] == 1
    assert portal.get(pdf(version)).content == downloaded.content


def test_an_earlier_report_and_manual_destinations_stay_outside_copy_access(
    portal,
    reader,
    link,
    accessioner,
    drafted,
    another_case,
    signer,
    renderer,
    assistant,
    supervisor,
    accession_args,
    make_user,
):
    old = sign(signer, drafted)
    for method in ("print", "fax"):
        add(accessioner, another_case, link, method)
    manual = second_report(another_case, assistant, supervisor, signer)
    copied = accession_case(actor=accessioner, **accession_args())
    add(accessioner, copied, link)
    version = second_report(copied, assistant, supervisor, signer)
    assert numbers(portal.get(cases())) == [copied.number]
    assert [row.current for row in linked(portal, figures(home(portal))["new-reports"])] == [
        version.number
    ]
    denied(portal, drafted, old)
    denied(portal, another_case, manual)
    parent = Client.objects.create(name="Example network")
    link.client.parent = parent
    link.client.save(update_fields=["parent"])
    parent_reader = make_user("parent-reader", client=parent)
    PortalAccess.objects.create(user=parent_reader, client=parent, whole_organization=True)
    portal.force_login(parent_reader)
    denied(portal, copied, version)
    assert not reads(parent_reader).exists()

    type(reader).objects.filter(pk=reader.pk).update(is_active=False)
    assert not portal_cases(reader).exists() and not portal_versions(reader).exists()
    type(reader).objects.filter(pk=reader.pk).update(is_active=True, client=parent)
    portal.force_login(reader)
    assert home(portal).context["work"] is None
    denied(portal, copied, version)


@pytest.mark.django_db(transaction=True)
def test_withdrawal_during_detail_drawing_cannot_split_the_read(
    portal, reader, link, accessioner, drafted, signer, renderer, monkeypatch
):
    selected = add(accessioner, drafted, link)
    version = sign(signer, drafted)
    original = portal_case_views.signed_versions

    def withdraw_before_loading_versions(user, pk):
        _commit_elsewhere(lambda: withdraw_copy(**withdrawal(accessioner, selected)))
        return original(user, pk)

    with monkeypatch.context() as patch:
        patch.setattr(portal_case_views, "signed_versions", withdraw_before_loading_versions)
        page = portal.get(detail(drafted))
    assert page.status_code == 200 and version.number.encode() in page.content
    assert reads(reader).get(object_type="reports.reportversion").object_id == str(version.pk)
    denied(portal, drafted, version)


@pytest.mark.parametrize("signed", [False, True], ids=["held", "signed"])
def test_copy_home_and_lists_use_constant_queries_for_one_and_forty_cases(
    portal, link, accessioner, accession_args, signer, hold_reason, signed
):
    def add_case():
        item = accession_case(actor=accessioner, **accession_args())
        add(accessioner, item, link)
        if not signed:
            raised(accessioner, item, hold_reason)
            return
        # Use the same complete synthetic bundle as the report delivery scaling tests.
        pk, _ = insert_version(item, signer, at=timezone.now())
        insert_file(pk)
        copies.freeze(ReportVersion(pk=pk), copies.for_signing(item.pk))

    def measured(count):
        reset_queries()
        with CaptureQueriesContext(connection) as queries:
            totals = figures(home(portal))
        assert_home_aggregate_queries(queries)
        lengths = [len(queries)]
        for key in ("cases-in-progress", "cases-held", "new-reports"):
            figure = totals[key]
            expected = count if (key == "new-reports") == signed else 0
            assert figure["count"] == expected
            with CaptureQueriesContext(connection) as captured:
                rows = linked(portal, figure)
            assert len(rows) == min(expected, 25) and all(row.copy_only for row in rows)
            lengths.append(len(captured))
        return lengths

    add_case()
    one = measured(1)
    for _ in range(39):
        add_case()
    assert measured(40) == one
