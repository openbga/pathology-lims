"""Portal addenda share the version scope and report-queue rules of signed originals."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection, reset_queries
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.models import Priority
from clients import portal_cases
from clients.models import ClientSite, ClinicianAffiliation, PortalAccess
from clients.portal_cases import ADDENDUM_OR_AMENDED, additional_reports
from clients.tests.test_portal_cases import cases, detail, pdf, reads
from clients.tests.test_portal_cases import portal as portal
from clients.tests.test_portal_cases import reader as reader
from clients.tests.test_portal_home import figures, home, linked, second_report
from core.models import AccessRecord
from histology.tests.helpers import accession_case
from reports.delivery import withdraw_copy
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import *  # noqa: F403 - issue real signed reports with these fixtures
from reports.tests.conftest import IDENTIFIER_VALUE, grant_sign_out, sign
from reports.tests.test_delivery import add, withdrawal
from reports.tests.test_delivery import link as link

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]
ADDITIONS = "addenda-and-amended-reports"


def test_count_tracks_exact_versions_and_is_unchanged_after_opening(
    portal,
    reader,
    accessioner,
    accession_args,
    assistant,
    supervisor,
    signer,
    identified,
    lab,
):
    urgent = Priority.objects.create(code="RUSH", name="Rush", position=1)
    item = accession_case(actor=accessioner, **accession_args(demonstration=True, priority=urgent))
    first = second_report(item, assistant, supervisor, signer)
    second = addendum(signer, item, first, text="Synthetic additions kept within the report.")
    third = addendum(signer, item, second)

    def queued(key):
        figure = figures(home(portal))[key]
        return {row.current for row in linked(portal, figure)}

    response = home(portal)
    figure = figures(response)[ADDITIONS]
    assert figure["url"] == reverse("portal:cases", query={"queue": ADDENDUM_OR_AMENDED})
    assert (figure["count"], figure["oldest_at"], figure["ahead"], figure["demonstration"]) == (
        2,
        second.signed_at,
        2,
        2,
    )
    for private in (identified.family_name, IDENTIFIER_VALUE, first.number, second.number):
        assert private.encode() not in response.content
    assert not AccessRecord.objects.filter(account=reader).exists()
    list_response = portal.get(figure["url"])
    assert b"Addendum or amended" in list_response.content
    assert b"Synthetic additions kept within the report" not in list_response.content
    rows = list_response.context["page_obj"]
    assert {row.current for row in rows} == {second.number, third.number}
    assert queued("new-reports") == {first.number, second.number, third.number}
    assert not reads(reader).filter(object_type="reports.reportversion").exists()

    assert portal.get(pdf(second)).status_code == 200
    assert queued("new-reports") == {first.number, third.number}
    assert queued(ADDITIONS) == {second.number, third.number}
    assert portal.get(detail(item)).status_code == 200
    assert queued("new-reports") == set()
    assert queued(ADDITIONS) == {second.number, third.number}


@pytest.mark.parametrize("issue", (addendum, amendment))
def test_additions_apply_laboratory_midnight_and_exclude_future_signatures(
    reader, drafted, signer, settings, issue
):
    first = sign(signer, drafted)
    added = issue(signer, drafted, first)
    signed_at = added.signed_at.astimezone(UTC)
    settings.TIME_ZONE = "Pacific/Honolulu" if signed_at.hour < 10 else "Pacific/Kiritimati"
    zone = ZoneInfo(settings.TIME_ZONE)
    signed_on = signed_at.astimezone(zone).date()
    assert signed_on != signed_at.date()
    last_day = datetime.combine(signed_on + timedelta(days=29), time.max, tzinfo=zone)
    after_window = datetime.combine(signed_on + timedelta(days=30), time.min, tzinfo=zone)

    assert not additional_reports(reader, signed_at - timedelta(microseconds=1)).exists()
    for now in (signed_at, last_day):
        assert list(additional_reports(reader, now).values_list("pk", flat=True)) == [added.pk]
    assert not additional_reports(reader, after_window).exists()


@pytest.mark.parametrize("issue", (addendum, amendment))
def test_copy_scope_and_count_survive_overlapping_paths_until_the_last_route_is_withdrawn(
    portal,
    reader,
    signer,
    accessioner,
    accession_args,
    assistant,
    supervisor,
    lab,
    link,
    make_user,
    issue,
):
    other_site = ClientSite.objects.create(client=link.client, name="Synthetic south site")
    second_link = ClinicianAffiliation.objects.create(
        client=link.client, site=other_site, clinician=link.clinician
    )
    item = accession_case(
        actor=accessioner, **accession_args(submitter_reference="SYNTHETIC-PRIVATE-REF")
    )
    first_copy = add(accessioner, item, link)
    second_copy = add(accessioner, item, second_link)
    original = second_report(item, assistant, supervisor, signer)
    new = issue(signer, item, original)
    outsider = make_user("shared-addenda", client=link.client)
    grant = PortalAccess.objects.create(user=outsider, client=link.client)
    grant.sites.add(link.site, other_site)
    portal.force_login(outsider)

    def copy_rows():
        return linked(portal, figures(home(portal))[ADDITIONS])

    assert [(row.current, row.reference, row.copy_only) for row in copy_rows()] == [
        (new.number, None, True)
    ]
    refused = portal.post(cases(), {"queue": ADDENDUM_OR_AMENDED, "q": item.submitter_reference})
    assert refused.context["page_obj"].paginator.count == 0
    assert item.submitter_reference.encode() not in refused.content
    assert portal.get(detail(item)).status_code == 200
    link.site.is_active = False
    link.site.save(update_fields=["is_active"])
    assert [row.current for row in copy_rows()] == [new.number]
    withdraw_copy(**withdrawal(accessioner, second_copy))
    assert copy_rows() == []
    assert portal.get(pdf(new)).status_code == 404

    link.site.is_active = True
    link.site.save(update_fields=["is_active"])
    assert [row.current for row in copy_rows()] == [new.number]
    withdraw_copy(**withdrawal(accessioner, first_copy))
    assert copy_rows() == []
    assert portal.get(detail(item)).status_code == 404
    for version in (original, new):
        assert portal.get(pdf(version)).status_code == 404
    assert not reads(outsider).filter(kind="file").exists()

    # A move invalidates the old grant. Only independent access in the new organization
    # can restore the report, and the order supplies the reference there.
    type(outsider).objects.filter(pk=outsider.pk).update(client=reader.client)
    assert portal.get(pdf(new)).status_code == 404
    queue = reverse("portal:cases", query={"queue": ADDENDUM_OR_AMENDED})
    assert portal.get(queue).context["page_obj"].paginator.count == 0
    PortalAccess.objects.filter(pk=grant.pk).update(whole_organization=True, client=reader.client)
    assert portal.get(pdf(new)).status_code == 200
    assert [row.reference for row in copy_rows()] == [item.submitter_reference]

    portal.force_login(reader)
    assert [row.reference for row in copy_rows()] == [item.submitter_reference]
    assert portal.get(pdf(new)).status_code == 200


def test_version_relationships_only_name_versions_in_the_authorized_result(
    portal, reader, drafted, signer, monkeypatch
):
    first = sign(signer, drafted)
    second = addendum(signer, drafted, first)
    third = addendum(signer, drafted, second)
    scope = portal_cases.portal_versions
    # Exercise a partial visible set. Current destination inheritance usually grants or
    # removes the whole chain together, but relationship links must use the exact scope.
    monkeypatch.setattr(
        portal_cases, "portal_versions", lambda user: scope(user).exclude(pk=second.pk)
    )
    response = portal.get(detail(drafted))
    assert response.status_code == 200
    assert second.number.encode() not in response.content
    assert b"Addendum" in response.content and pdf(third).encode() in response.content
    assert pdf(first).encode() in response.content
    assert {row["number"] for row in response.context["versions"]} == {first.number, third.number}
    assert not any(row["addenda"] or row["target_number"] for row in response.context["versions"])
    assert set(
        reads(reader)
        .filter(object_type="reports.reportversion")
        .values_list("object_id", flat=True)
    ) == {str(first.pk), str(third.pk)}
    assert portal.get(pdf(second)).status_code == 404


@pytest.mark.parametrize("final_issue", (addendum, amendment))
def test_queue_and_case_queries_do_not_grow_with_forty_additions(
    portal, drafted, signer, make_user, final_issue
):
    base = sign(signer, drafted)
    versions = [addendum(signer, drafted, base)]
    queue = reverse("portal:cases", query={"queue": ADDENDUM_OR_AMENDED})

    def measure():
        sizes, results = {}, {}
        pages = {"home": reverse("portal:home"), "queue": queue, "case": detail(drafted)}
        for key, address in pages.items():
            reset_queries()
            with CaptureQueriesContext(connection) as queries:
                response = portal.get(address)
            assert response.status_code == 200
            sizes[key] = len(queries)
            results[key] = response
        return sizes, results

    first_sizes, first = measure()
    assert figures(first["home"])[ADDITIONS]["count"] == 1
    assert first["queue"].context["page_obj"].paginator.count == 1
    assert len(first["case"].context["versions"]) == 2
    signers = [
        signer,
        *(grant_sign_out(make_user(f"addenda-signer-{i}", "pathologist")) for i in range(4)),
    ]
    versions.extend(addendum(signers[i % len(signers)], drafted, base) for i in range(1, 39))
    versions.append(final_issue(signers[39 % len(signers)], drafted, base))
    forty_sizes, forty = measure()
    assert first_sizes == forty_sizes
    assert figures(forty["home"])[ADDITIONS]["count"] == 40
    assert forty["queue"].context["page_obj"].paginator.count == 40
    assert len(forty["case"].context["versions"]) == 41
    assert [row.current for row in forty["queue"].context["page_obj"]] == [
        version.number for version in versions[:25]
    ]
    page_two = portal.post(
        cases(), {"queue": ADDENDUM_OR_AMENDED, "q": drafted.number, "page": 2, "sort": "reference"}
    )
    assert page_two.context["page_obj"].paginator.count == 40
    assert [row.current for row in page_two.context["page_obj"]] == [
        version.number for version in versions[25:]
    ]
    assert page_two.context["active_filters"][0]["value"] == "Addendum or amended"
