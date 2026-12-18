"""Signed outside-material reports use the same live portal grants as other reports."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from catalog.models import CaseKind
from catalog.tests.kinds import CASE_TYPE
from clients.models import ClientSite, PortalAccess
from clients.services import set_portal_access
from consultations.selectors import source_party
from consultations.tests.arrivals import MARKING, REFERENCE
from consultations.tests.test_intake import commit_checks
from core.models import AccessKind, AccessRecord
from histology.tests.helpers import accession_case
from reports import amendments
from reports.delivery import withdraw_copy
from reports.models import ReportFile, version_number
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import *  # noqa: F403 - ordinary signed-case fixtures
from reports.tests.conftest import sign, signed_in
from reports.tests.consultations import *  # noqa: F403 - outside-material fixtures
from reports.tests.consultations import LOCAL, REVISED, diagnose
from reports.tests.test_amendment_document import poppler
from reports.tests.test_delivery import add, withdrawal
from reports.tests.test_delivery import link as link

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("renderer")]

CORRECTED_NAME = "Zzcorrectedconsultation"
REASON = "Correct the synthetic printed details."


@pytest.fixture
def portal_account(make_user, supervisor):
    def create(name, organization, *sites):
        account = make_user(name, client=organization)
        set_portal_access(
            actor=supervisor,
            user_id=account.pk,
            expected_client_id=organization.pk,
            sites=sites,
            whole_organization=not sites,
        )
        return account

    return create


def case_url(case):
    return reverse("portal:case", args=[case.pk])


def pdf_url(number):
    return reverse("portal:download", args=[number])


def reads(response):
    return AccessRecord.objects.filter(request_ref=response["X-Request-ID"])


def refused(client, url, *private):
    response = client.get(url)
    assert response.status_code == 404 and "no-store" in response["Cache-Control"]
    assert all(value.encode() not in response.content for value in private)
    assert not reads(response).exists()


def checked_pdf(client, account, version, expected):
    response = client.get(pdf_url(version.number))
    assert response.status_code == 200 and response.content == expected
    assert response.headers["Content-Type"] == "application/pdf"
    assert f'filename="{version.number}.pdf"' in response["Content-Disposition"]
    assert {"private", "no-store"}.issubset(response["Cache-Control"].replace(" ", "").split(","))
    assert (
        reads(response)
        .filter(
            kind=AccessKind.FILE,
            capacity="client",
            account=account,
            object_type="reports.reportversion",
            object_id=str(version.pk),
        )
        .count()
        == reads(response).count()
        == 1
    )
    return response.content


def stored(version):
    return bytes(ReportFile.objects.with_pdf().get(version_id=version.pk).pdf)


def test_consultation_order_and_explicit_portal_copy_follow_live_scope(
    client, portal_account, make_user, ready, signer, viewer_signer, accessioner, supervisor, link
):
    sibling = ClientSite.objects.create(client=ready.client, code="GREEN", name="Green office")
    whole = portal_account("consultation-whole", ready.client)
    local = portal_account("consultation-local", ready.client, ready.site)
    elsewhere = portal_account("consultation-elsewhere", ready.client, sibling)
    ungranted = make_user("consultation-ungranted", client=ready.client)
    copied = portal_account("consultation-copy", link.client, link.site)
    selected = add(accessioner, ready, link)
    name = ready.patient.family_name
    private = (ready.number, name, REFERENCE, LOCAL, REVISED, CORRECTED_NAME)

    client.force_login(local)
    before = client.get(case_url(ready))
    assert before.status_code == 200 and not before.context["versions"]
    assert b"No signed report yet" in before.content and LOCAL.encode() not in before.content
    refused(client, pdf_url(version_number(ready.number, 1)), *private)
    first = sign(signer, ready)
    first_pdf = stored(first)

    changes = (("diagnosis:A", REVISED), ("family_name", CORRECTED_NAME))
    draft = saved(viewer_signer, ready, first, reason=REASON, values=changes)
    staged = client.get(case_url(ready))
    assert [row["number"] for row in staged.context["versions"]] == [first.number]
    assert CORRECTED_NAME.encode() not in staged.content and REVISED.encode() not in staged.content
    refused(client, pdf_url(version_number(ready.number, 2)), *private)
    with signed_in(viewer_signer):
        reviewed = amendments.preview_amendment(
            viewer_signer, ready.pk, first.pk, expected_revision=draft.revision
        )
    final = amendment(viewer_signer, ready, first, seen=reviewed.seen)
    final_pdf = stored(final)

    for account in (whole, local, copied):
        client.force_login(account)
        page = client.get(case_url(ready))
        assert page.status_code == 200 and "no-store" in page["Cache-Control"]
        assert name.encode() in page.content
        assert page.context["case"].reference == (None if account == copied else REFERENCE)
        assert (REFERENCE.encode() in page.content) == (account != copied)
        current, earlier = page.context["versions"]
        assert current["number"] == final.number and current["replaces_number"] == first.number
        assert earlier["number"] == first.number and earlier["replacement_number"] == final.number
        assert (
            reads(page)
            .filter(
                account=account,
                capacity="client",
                kind=AccessKind.RECORD,
                object_type="cases.case",
                object_id=str(ready.pk),
                patient_at_read_id=ready.patient_id,
            )
            .exists()
        )
        assert set(
            reads(page)
            .filter(
                account=account,
                capacity="client",
                kind=AccessKind.RECORD,
                object_type="reports.reportversion",
            )
            .values_list("object_id", flat=True)
        ) == {str(first.pk), str(final.pk)}
        for hidden in (
            LOCAL,
            REVISED,
            CORRECTED_NAME,
            REASON,
            MARKING.strip(),
            "Example outside wording",
        ):
            assert hidden.encode() not in page.content
        checked_pdf(client, account, first, first_pdf)
        checked_pdf(client, account, final, final_pdf)

    original_text = " ".join(poppler(first_pdf, "-layout").decode().split())
    amended_text = " ".join(poppler(final_pdf, "-layout").decode().split())
    for wording in (original_text, amended_text):
        assert "Consultation on outside material" in wording and "00-OC α/17" in wording
        assert not any(text in wording for text in ("Example outside wording", "Example 007"))
    assert name in original_text and LOCAL in original_text and REVISED not in original_text
    assert CORRECTED_NAME in amended_text and REVISED in amended_text
    assert name not in amended_text and LOCAL not in amended_text

    for account in (elsewhere, ungranted):
        client.force_login(account)
        refused(client, case_url(ready), *private)
        for version in (first, final):
            refused(client, pdf_url(version.number), *private)

    withdraw_copy(**withdrawal(accessioner, selected))
    client.force_login(copied)
    refused(client, case_url(ready), *private)
    for version in (first, final):
        refused(client, pdf_url(version.number), *private)

    # The old signed URL still requires the account's current grant on every request.
    grant = PortalAccess.objects.get(user=local)
    set_portal_access(
        actor=supervisor,
        user_id=local.pk,
        expected_client_id=ready.client_id,
        expected_revision=grant.revision,
        sites=[sibling],
        reason="Synthetic transfer to the other office.",
    )
    client.force_login(local)
    for version in (first, final):
        refused(client, pdf_url(version.number), *private)
    client.force_login(whole)
    checked_pdf(client, whole, first, first_pdf)


def test_only_current_whole_organization_access_opens_an_unsited_consultation(
    client,
    portal_account,
    consultation_args,
    referring_lab,
    referring_site,
    referring_pathologist,
    accessioner,
    signer,
    supervisor,
    lab,
):
    args = consultation_args(site=None)
    args["consultation"]["party"] = source_party(
        accessioner, referring_lab.pk, None, referring_pathologist.pk
    )
    case = accession_case(actor=accessioner, **args)
    diagnose(case, signer, supervisor)
    issued = sign(signer, case)
    whole = portal_account("unsited-whole", referring_lab)
    scoped = portal_account("unsited-site", referring_lab, referring_site)
    expired = portal_account("unsited-expired", referring_lab)
    # Set up an already elapsed grant against PostgreSQL's real transaction clock.
    PortalAccess.objects.filter(user=expired).update(ends_at=timezone.now() - timedelta(days=1))
    commit_checks()
    for account in (scoped, expired):
        client.force_login(account)
        refused(client, case_url(case), case.number, REFERENCE)
        refused(client, pdf_url(issued.number), case.number, REFERENCE)
    client.force_login(whole)
    page = client.get(case_url(case))
    assert page.status_code == 200 and page.context["case"].reference == REFERENCE
    checked_pdf(client, whole, issued, stored(issued))


def test_portal_keeps_earlier_workflow_report_for_reused_consultation_catalog_type(
    client, portal_account, drafted, signer, supervisor, surgical
):
    CASE_TYPE.change(supervisor, surgical, kind=CaseKind.CONSULTATION)
    issued = sign(signer, drafted)
    account = portal_account("earlier-order", drafted.client)
    client.force_login(account)
    page = client.get(case_url(drafted))
    assert page.status_code == 200 and [row["number"] for row in page.context["versions"]] == [
        issued.number
    ]
    expected = stored(issued)
    assert "Consultation on outside material" not in poppler(expected, "-layout").decode()
    checked_pdf(client, account, issued, expected)
