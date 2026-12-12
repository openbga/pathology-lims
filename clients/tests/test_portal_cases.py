"""Portal client access to synthetic cases, signed versions and the PDFs as issued."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.db import DatabaseError, connection
from django.test import Client as Browser
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import reverse
from django.utils import timezone

from cases.tests import issued
from cases.tests.test_corrections import details_of
from clients import portal_case_views
from clients.models import ClientSite, PortalAccess
from clients.portal_cases import ON_HOLD
from core import access, patient_information
from core.models import AccessRecord, UserPreference
from histology.tests.helpers import accession_case
from patients.services import create_patient, update_patient
from reports.models import ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.conftest import *  # noqa: F403 - use the actual sign-out workflow
from reports.tests.conftest import IDENTIFIER_VALUE, sign
from reports.tests.test_readers import tamper

pytestmark = pytest.mark.django_db


@pytest.fixture
def reader(make_user, clinic):
    user = make_user("portal-case-reader", client=clinic)
    PortalAccess.objects.create(user=user, client=clinic, whole_organization=True)
    return user


@pytest.fixture
def portal(client, reader):
    client.force_login(reader)
    return client


@pytest.fixture
def signed(renderer, signer, drafted, identified):
    return sign(signer, drafted)


def cases():
    return reverse("portal:cases")


def detail(case):
    return reverse("portal:case", args=[case.pk])


def pdf(version):
    return reverse("portal:download", args=[version.number])


def reads(reader):
    return AccessRecord.objects.filter(account=reader, capacity="client").order_by("pk")


def numbers(response):
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    return [row.number for row in response.context["page_obj"]]


def test_only_signed_in_active_portal_accounts(client, make_user, clinic, case):
    urls = (
        reverse("portal:home"),
        cases(),
        reverse("portal:cases", query={"queue": ON_HOLD}),
        detail(case),
        reverse("portal:download", args=[case.number + "-R1"]),
    )
    for url in urls:
        response = client.get(url)
        assert response.status_code == 302 and reverse("account_login") in response.url
    for account, status in (
        (make_user("staff-reader", "admin", grant=True), 403),
        (make_user("owner-reader", is_superuser=True, is_staff=True), 403),
        (make_user("gone-reader", is_active=False, client=clinic), 302),
    ):
        client.force_login(account)
        for url in urls:
            assert client.get(url).status_code == status
    assert not AccessRecord.objects.exists()


def test_unsigned_list_and_detail_have_only_public_facts(portal, reader, drafted, another_case):
    page = portal.get(cases())
    assert set(numbers(page)) == {drafted.number, another_case.number}
    by_number = {row.number: row.status for row in page.context["page_obj"]}
    assert by_number == {drafted.number: "In progress", another_case.number: "Received"}
    # Showing the same patient on two rows is one read of their name.
    assert reads(reader).get().kind == "revealed"
    response = portal.get(detail(drafted))
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert b"No signed report yet" in response.content
    for body in [page.content.decode(), response.content.decode()]:
        assert "Zzcasefamily, Qqcasegiven" in body
        assert drafted.collected_on.isoformat() in body
        assert "data-vr-forget-content" in body
        # The help panel explains downloads even when no report has been signed.
        # The case itself must offer neither a signer nor any download.
        main = body.split("<main ", 1)[1].split("</main>", 1)[0]
        assert "Download PDF" not in main and "signer" not in main
        assert "/reports/" not in body
        for private in (
            "Ready for review",
            "Grossed",
            "Lesion of the forearm",
            "Compound melanocytic nevus",
            "Margins clear",
            "1970-03-15",
            "Skin, left forearm",
            "PT-000",
        ):
            assert private not in body
    assert list(reads(reader).values_list("kind", "object_type", "object_id")) == [
        ("revealed", "patients.patient", str(drafted.patient_id)),
        ("revealed", "patients.patient", str(drafted.patient_id)),
        ("record", "cases.case", str(drafted.pk)),
    ]


def test_signed_pages_show_only_metadata_and_download_checked_bytes(
    portal, reader, drafted, signer, signed
):
    signer.last_name = "Changed Since Signing"
    signer.save(update_fields=["last_name"])
    listing = portal.get(cases())
    assert numbers(listing) == [drafted.number]
    assert reads(reader).get().kind == "revealed"
    with override_settings(TIME_ZONE="Asia/Kathmandu"):
        response = portal.get(detail(drafted))
    assert signed.signed_display.encode() in response.content
    assert b"Latest" in response.content
    assert signed.signer.encode() in response.content
    assert b"Changed Since Signing" not in response.content
    file = ReportFile.objects.with_pdf().get(version_id=signed.pk)
    for body in (listing.content, response.content):
        assert b"Signed out" in body and pdf(signed).encode() in body
        assert file.pdf_sha256.encode() not in body
        assert b"Compound melanocytic nevus" not in body
        assert IDENTIFIER_VALUE.encode() not in body
        assert b"1970-03-15" not in body
    opened = reads(reader).filter(object_type="reports.reportversion").get()
    assert (opened.kind, opened.object_id) == ("record", str(signed.pk))
    assert reads(reader).filter(request_ref=opened.request_ref).count() == 3
    download = portal.get(pdf(signed))
    assert download.status_code == 200 and download.content == bytes(file.pdf)
    assert download["Content-Type"] == "application/pdf"
    assert download["Content-Disposition"] == f'attachment; filename="{signed.number}.pdf"'
    assert download["Content-Length"] == str(file.size)
    assert "private" in download["Cache-Control"] and "no-store" in download["Cache-Control"]
    assert "sandbox" in download["Content-Security-Policy"]
    assert download["X-Content-Type-Options"] == "nosniff"
    assert reads(reader).get(kind="file").object_id == str(signed.pk)
    assert reads(reader).count() == 5
    assert portal.get(reverse("reports:download", args=[signed.number])).status_code == 404


def test_signed_addenda_link_the_exact_targets_and_each_row_has_its_own_pdf(
    portal, reader, drafted, signed, signer, viewer_signer
):
    second = addendum(viewer_signer, drafted, signed, text="Synthetic addition A.")
    third = addendum(signer, drafted, signed, text="Synthetic addition B.")
    fourth = addendum(viewer_signer, drafted, second, text="Synthetic addition C.")
    versions = (fourth, third, second, signed)
    response = portal.get(detail(drafted))
    table = response.content.decode().split('aria-label="Signed reports"', 1)[1]
    table = table.split("</table>", 1)[0]
    rows = re.findall(r"<tr [^>]*>(.*?)</tr>", table.split("<tbody>", 1)[1], flags=re.S)
    assert len(rows) == len(versions)
    assert table.count("Latest") == 1 and "Latest" in rows[0]
    latest_badge = re.compile(r'<span class="vr-status"[^>]*>.*?Latest</span>', flags=re.S)
    assert latest_badge.search(rows[0])
    assert not any(latest_badge.search(row) for row in rows[1:])
    assert "Current for its findings" not in rows[0]
    assert all("Current for its findings" in row for row in rows[1:])
    assert "Original" in rows[-1]
    assert all("Addendum" in row for row in rows[:-1])
    for row, version, related in zip(
        rows,
        versions,
        (
            (f"#report-{second.number}",),
            (f"#report-{signed.number}",),
            (f"#report-{signed.number}", f"#report-{fourth.number}"),
            (f"#addenda-for-{signed.number}",),
        ),
        strict=True,
    ):
        assert re.findall(r'<a [^>]*href="([^"]+)"', row) == [*related, pdf(version)]
        assert version.signer in row and version.number in row
        assert "Download PDF" in row
        assert portal.get(pdf(version)).content == bytes(
            ReportFile.objects.with_pdf().get(version_id=version.pk).pdf
        )
    group = response.content.decode().split(f'id="addenda-for-{signed.number}"', 1)[1]
    group = group.split("</ul>", 1)[0]
    assert re.findall(r'<a [^>]*href="([^"]+)"', group) == [
        f"#report-{third.number}",
        f"#report-{second.number}",
    ]
    assert all(f"Synthetic addition {letter}" not in table for letter in "ABC")
    opened = reads(reader).filter(object_type="reports.reportversion")
    assert list(opened.filter(kind="record").values_list("object_id", flat=True)) == [
        str(version.pk) for version in versions
    ]
    assert list(opened.filter(kind="file").values_list("object_id", flat=True)) == [
        str(version.pk) for version in versions
    ]


def test_rechecking_access_on_every_request(portal, reader, signed, drafted, other_clinic):
    grant = reader.portal_access
    missing = reverse("portal:case", args=[drafted.pk + 999])
    missing_pdf = reverse("portal:download", args=["S26-999999-R1"])
    for url in (cases(), detail(drafted), pdf(signed)):
        assert portal.head(url).status_code == 200
    assert portal.post(pdf(signed)).status_code == portal.post(detail(drafted)).status_code == 405

    def hidden():
        assert numbers(portal.get(cases())) == []
        for outside, absent in [(detail(drafted), missing), (pdf(signed), missing_pdf)]:
            blocked, unknown = portal.get(outside), portal.get(absent)
            assert blocked.status_code == unknown.status_code == 404
            assert "no-store" in blocked["Cache-Control"]
            assert b"Zzcasefamily" not in blocked.content and b"%PDF" not in blocked.content
            assert drafted.number.encode() not in blocked.content
            # Ignore the shell's per-request CSRF token when comparing the two messages.
            assert (
                blocked.content.split(b"<main ", 1)[1].split(b"</main>", 1)[0]
                == unknown.content.split(b"<main ", 1)[1].split(b"</main>", 1)[0]
            )
        assert not reads(reader).exists()

    grant.ends_at = timezone.now() - timedelta(days=1)
    grant.save()
    hidden()
    grant.ends_at = None
    grant.whole_organization = False
    grant.save()
    hidden()
    grant.whole_organization = True
    grant.save()
    assert portal.head(pdf(signed)).status_code == 200
    type(reader).objects.filter(pk=reader.pk).update(client=other_clinic)
    hidden()
    # Even a whole-organization grant in the new organization cannot see the original.
    PortalAccess.objects.filter(pk=grant.pk).update(whole_organization=True, client=other_clinic)
    hidden()


def test_site_access_excludes_unsited_and_other_sites_and_tracks_changes(
    portal, reader, clinic, clinic_site, accessioner, accession_args, drafted, signed
):
    second = ClientSite.objects.create(client=clinic, code="OTHER", name="Other site")
    first_case = accession_case(actor=accessioner, **accession_args(site=clinic_site))
    second_case = accession_case(actor=accessioner, **accession_args(site=second))
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save()
    grant.sites.add(clinic_site)
    assert numbers(portal.get(cases())) == [first_case.number]
    assert portal.get(detail(drafted)).status_code == portal.get(pdf(signed)).status_code == 404
    assert portal.get(detail(second_case)).status_code == 404
    assert numbers(portal.post(cases(), {"q": second_case.number})) == []
    assert portal.get(detail(first_case)).status_code == 200
    clinic_site.is_active = False
    clinic_site.save()
    assert numbers(portal.get(cases())) == []
    assert portal.get(detail(first_case)).status_code == 404
    grant.sites.add(second)
    assert numbers(portal.get(cases())) == [second_case.number]
    grant.sites.remove(second)
    assert portal.get(detail(second_case)).status_code == 404


def test_scope_excludes_cancelled_and_unrelated_cases_even_for_the_same_patient(
    portal, reader, clinic, other_clinic, accessioner, accession_args, case
):
    clinic.parent = other_clinic
    clinic.save()
    foreign = accession_case(actor=accessioner, **accession_args(client=other_clinic))
    issued.cancel_case(actor=accessioner, case_id=case.pk, reason="Duplicate request.")
    assert numbers(portal.get(cases())) == []
    for item in [case, foreign]:
        assert portal.get(detail(item)).status_code == 404
        assert numbers(portal.post(cases(), {"q": item.number})) == []
    assert not reads(reader).exists()


def test_search_exact_reference_or_number_and_only_the_names_that_are_shown(
    portal, reader, accessioner, accession_args, supervisor, female, caplog
):
    patient = create_patient(
        actor=supervisor,
        sex=female,
        family_name="ZzSierra",
        given_names="Test ZzNorth",
        other_names="ZzFormer",
        phone="5550199",
    )
    item = accession_case(
        actor=accessioner,
        **accession_args(patient=patient.pk, submitter_reference="REF-3290"),
    )
    for query in (item.number.lower(), "ref-3290", "zznorth ZZsierr", "ZzSierra, Test"):
        response = portal.post(cases(), {"q": query})
        assert numbers(response) == [item.number]
        body = response.content.decode()
        assert 'autocomplete="off"' in body
        assert "ZzFormer" not in body and "5550199" not in body
        assert "Search: Applied" in body
        for attribute in re.findall(r'(?:href|action|src)="([^"]*)"', body):
            assert query not in attribute
        assert 'method="post" id="case-search"' in body
    for query in (item.number[:-1], "REF-32", "ZzFormer", "5550199", "ZzNoMatch"):
        response = portal.post(cases(), {"q": query})
        assert numbers(response) == []
        assert b"No cases match this search" in response.content
        assert query.encode() not in response.content
    assert reads(reader).count() == 4
    assert not reads(reader).exclude(kind="revealed", object_id=str(patient.pk)).exists()
    assert "ZzSierra" not in str(list(UserPreference.objects.filter(user=reader).values()))
    assert "ZzSierra" not in str(dict(portal.session))
    wrong_method = portal.get(cases(), {"q": "ZzSierra"})
    assert wrong_method.status_code == 302 and wrong_method.url == cases()
    assert "zzsierra" not in caplog.text.lower() and "zznomatch" not in caplog.text.lower()


def test_invalid_or_forged_search_returns_no_rows_or_entered_values(portal, reader, case):
    for data in (
        {"q": "ZzPrivate" * 30},
        {"q": "ZzPrivate\0"},
        {"q": "ZzPrivate", "page": "-1"},
        {"q": "ZzPrivate", "per_page": "200"},
        {"q": "ZzPrivate", "sort": "ZzPrivate"},
    ):
        response = portal.post(cases(), data)
        assert b"These filters cannot be applied" in response.content
        assert b"ZzPrivate" not in response.content and case.number.encode() not in response.content
        assert patient_information.protects(response.wsgi_request)
        assert response.wsgi_request.sensitive_post_parameters == "__ALL__"
    browser = Browser(enforce_csrf_checks=True)
    browser.force_login(reader)
    refused = browser.post(cases(), {"q": "ZzPrivate"})
    assert refused.status_code == 403 and b"ZzPrivate" not in refused.content
    assert patient_information.protects(refused.wsgi_request)
    assert not reads(reader).exists()


def test_empty_or_rejected_search_keeps_only_valid_presentation_inputs(portal, reader, case):
    for query in ("ZzNoMatch", "ZzPrivate" * 30):
        data = {"q": query, "current_sort": "-reference", "per_page": "50"}
        response = portal.post(cases(), data)
        assert b'name="current_sort" value="-reference"' in response.content
        assert b'name="per_page" value="50"' in response.content
        assert query.encode() not in response.content
    assert not reads(reader).exists()
    assert not UserPreference.objects.filter(user=reader).exists()


def test_search_pagination_sort_and_constant_query_count(
    portal, reader, case, accessioner, accession_args
):
    def query_page(**data):
        with CaptureQueriesContext(connection) as captured:
            page = portal.post(cases(), {"q": "Qqcase", "current_sort": "-number", **data})
        return page, len(captured)

    first, before = query_page()
    assert numbers(first) == [case.number]
    extras = [accession_case(actor=accessioner, **accession_args()) for _ in range(39)]
    first, after = query_page()
    assert after == before
    assert numbers(first) == [item.number for item in reversed(extras[-25:])]
    assert first.context["page_obj"].paginator.count == 40
    assert b'form="case-search" name="page" value="2"' in first.content
    assert b'form="case-search" class="vr-sort" name="sort"' in first.content
    assert b'form="case-search"' in first.content
    assert b"Qqcase" not in b" ".join(re.findall(rb'(?:href|action)="([^"]*)"', first.content))
    second, _ = query_page(page=2)
    assert numbers(second) == [item.number for item in reversed(extras[:14])] + [case.number]
    together, _ = query_page(per_page=50, sort="number")
    assert len(numbers(together)) == 40 and numbers(together)[0] == case.number
    assert reads(reader).count() == 4


@pytest.mark.parametrize("damage", ["missing", "size", "checksum"])
def test_missing_or_damaged_pdf_fails_closed(portal, reader, signed, damage, monkeypatch):
    if damage == "missing":
        monkeypatch.setattr(ReportFile.objects, "with_pdf", ReportFile.objects.none)
    else:
        change = "size = size - 1" if damage == "size" else "pdf_sha256 = repeat('0', 64)"
        tamper(f"UPDATE reports_reportfile SET {change} WHERE version_id = %s", [signed.pk])
    answer = portal.get(pdf(signed))
    assert answer.status_code == 500
    assert b"%PDF" not in answer.content and signed.number.encode() not in answer.content
    assert "no-store" in answer["Cache-Control"] and "Content-Disposition" not in answer
    assert not reads(reader).exists()


def test_access_record_failure_withholds_the_answer(portal, reader, signed, drafted, monkeypatch):
    def failed(*args, **kwargs):
        raise DatabaseError("access records unavailable")

    monkeypatch.setattr(access, "write", failed)
    portal.raise_request_exception = False
    for url in [cases(), detail(drafted), pdf(signed)]:
        response = portal.get(url)
        assert response.status_code == 500
        assert b"Zzcasefamily" not in response.content and b"%PDF" not in response.content
    assert not reads(reader).exists()


def test_no_name_means_no_disclosure_or_identifier_search(
    portal, reader, accessioner, accession_args, supervisor, female, mrn
):
    patient = create_patient(
        actor=supervisor, sex=female, identifiers=[(mrn, "Example Hospital", "ZzOnly-441")]
    )
    item = accession_case(actor=accessioner, **accession_args(patient=patient.pk))
    assert numbers(portal.post(cases(), {"q": "ZzOnly-441"})) == []
    for url in (cases(), detail(item)):
        response = portal.get(url)
        assert b"Name not recorded" in response.content
        assert b"ZzOnly-441" not in response.content
    assert reads(reader).get().kind == "record"


def test_corrected_patient_name_and_frozen_report(portal, drafted, signed, supervisor, patient):
    first = portal.get(pdf(signed)).content
    patient.refresh_from_db()
    update_patient(
        actor=supervisor,
        patient_id=patient.pk,
        expected_revision=patient.revision,
        reason="Correct the spelling",
        family_name="ZzCorrected",
    )
    assert numbers(portal.post(cases(), {"q": "Zzcasefamily"})) == []
    assert numbers(portal.post(cases(), {"q": "ZzCorrected"})) == [drafted.number]
    assert b"ZzCorrected" in portal.get(detail(drafted)).content
    assert portal.get(pdf(signed)).content == first


def test_site_grant_covers_signed_versions_only_at_an_active_granted_site(
    portal, reader, drafted, signer, supervisor, clinic_site, renderer, identified
):
    issued.correct_case(
        actor=supervisor,
        case_id=drafted.pk,
        reason="Correct the site.",
        **details_of(drafted, site=clinic_site.pk),
    )
    signed = sign(signer, drafted)
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save()
    grant.sites.add(clinic_site)
    assert portal.get(pdf(signed)).status_code == 200
    assert portal.get(detail(drafted)).status_code == 200
    clinic_site.is_active = False
    clinic_site.save()
    assert portal.get(pdf(signed)).status_code == portal.get(detail(drafted)).status_code == 404
    assert reads(reader).filter(kind="file").count() == 1


def _commit_elsewhere(action):
    """Complete a separate transaction during the page's REPEATABLE READ snapshot."""

    def worker():
        try:
            return action()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as workers:
        return workers.submit(worker).result(timeout=30)


@pytest.mark.django_db(transaction=True)
def test_concurrent_signing_does_not_mark_an_unseen_version_open(
    portal, reader, drafted, signer, renderer, identified, monkeypatch
):
    original = portal_case_views.signed_versions

    def sign_before_loading_versions(user, pk):
        _commit_elsewhere(lambda: sign(signer, drafted))
        return original(user, pk)

    with monkeypatch.context() as patch:
        patch.setattr(portal_case_views, "signed_versions", sign_before_loading_versions)
        page = portal.get(detail(drafted))
    signed = ReportVersion.objects.get()
    assert b"In progress" in page.content and signed.number.encode() not in page.content
    assert not reads(reader).filter(object_type="reports.reportversion").exists()
    assert signed.number.encode() in portal.get(detail(drafted)).content
    assert reads(reader).get(object_type="reports.reportversion").object_id == str(signed.pk)


@pytest.mark.django_db(transaction=True)
def test_reassignment_before_the_case_query_excludes_a_previously_visible_case(
    portal, reader, clinic_site, accession_args, accessioner, monkeypatch
):
    item = accession_case(actor=accessioner, **accession_args(site=clinic_site))
    grant = reader.portal_access
    grant.whole_organization = False
    grant.save()
    grant.sites.add(clinic_site)
    assert numbers(portal.get(cases())) == [item.number]

    from clients import portal as gate

    reload = gate.reading_account

    def move_before_reading(request):
        _commit_elsewhere(
            lambda: issued.correct_case(
                actor=accessioner,
                case_id=item.pk,
                reason="The requisition listed no site.",
                **details_of(item, site=None),
            )
        )
        return reload(request)

    with monkeypatch.context() as patch:
        patch.setattr(gate, "reading_account", move_before_reading)
        assert portal.get(detail(item)).status_code == 404
    assert numbers(portal.get(cases())) == []
    assert not reads(reader).filter(kind="record").exists()


def test_only_explicit_presentation_choices_are_saved_after_a_valid_search(portal, reader, case):
    settings = UserPreference.objects.filter(user=reader, key="page:portal:cases")
    query = {"q": "Zzcase", "ZzPrivate": "unrelated", "arbitrary": "Zzcase"}
    response = portal.post(cases(), {**query, "sort": "reference", "per_page": 25})
    assert response.wsgi_request.vr_grid.query == ""
    assert settings.get().value == {"sort": "reference"}
    portal.post(cases(), {**query, "resize": "1", "per_page": 50, "current_sort": "-number"})
    assert settings.get().value == {"sort": "reference", "per_page": 50}
    for invalid in [{"sort": "Zzcase"}, {"resize": "1", "per_page": 500}, {"q": "Zzcase" * 80}]:
        response = portal.post(cases(), {**query, "sort": "-number", **invalid})
        assert b"These filters cannot be applied" in response.content
    # A pager in an older tab does not replace choices made in a newer one.
    portal.post(cases(), {**query, "page": 1, "per_page": 25, "current_sort": "number"})
    assert settings.get().value == {"sort": "reference", "per_page": 50}
    current = portal.get(cases())
    assert current.context["q"] == ""
    assert current.context["sort"] == "reference"
    assert current.context["page_obj"].paginator.per_page == 50
