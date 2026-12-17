"""PR 20 report-reader contracts across sessions, grant sources, and staff and portal roles
(review round 1, the reviewer's module adopted; SO10: metadata stays within the case scope)."""

import logging
from collections import Counter
from datetime import timedelta

import pytest
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.contrib.auth.models import Group, Permission
from django.contrib.messages import get_messages
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from accounts.models import CapabilityEnd, KeptDraft, SignInEvent, SignInFactor
from accounts.roles import PATIENT_CAPABILITY, SIGN_OUT_CAPABILITY
from cases.tests.conftest import PASSWORD
from clients.models import PortalAccess
from core.models import AccessRecord, AuditEvent, RevealConfirmationRule
from jobs.models import Notice
from reports import selectors
from reports.models import ReportFile, ReportVersion
from reports.tests.conftest import IDENTIFIER_VALUE, nothing_signed, seen_by, sign

pytestmark = pytest.mark.django_db
PATIENT_VALUES = ("Zzcasefamily", "Qqcasegiven", IDENTIFIER_VALUE)
DIAGNOSIS = "Compound melanocytic nevus."


@pytest.fixture
def issued(renderer, signer, drafted, identified):
    return sign(signer, drafted)


def end_grant(user, codename):
    grant = Permission.objects.get(codename=codename, content_type__app_label="accounts")
    CapabilityEnd.objects.create(
        user=user, permission=grant, ends_at=timezone.now() - timedelta(days=1)
    )
    return grant


def assert_reads(response, user, *expected):
    """Compare the exact access records for this response, with its account, target and capacity."""
    assert "no-store" in response["Cache-Control"]
    rows = AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).values_list(
        "account_id", "capacity", "kind", "object_type", "object_id", "emergency_use_id"
    )
    assert Counter(rows) == Counter(
        (user.pk, "laboratory", kind, model, str(pk), None) for kind, model, pk in expected
    )


def assert_no_values(text, values):
    for value in values:
        assert value not in text


@pytest.mark.parametrize("organization", ["clinic", "other_clinic"])
def test_whole_organization_portal_grant_opens_no_report_or_case_panel(
    client, make_user, organization, request, issued, drafted
):
    clinic = request.getfixturevalue(organization)
    reader = make_user("review-portal", client=clinic)
    PortalAccess.objects.create(user=reader, client=clinic, whole_organization=True)
    client.force_login(reader)
    for route, key in [
        ("reports:version", issued.number),
        ("reports:download", issued.number),
        ("reports:sign", drafted.pk),
        ("cases:detail", drafted.pk),
        ("signout:case", drafted.pk),
    ]:
        answer = client.get(reverse(route, args=[key]))
        assert answer.status_code in (403, 404)
        if route in {"reports:version", "reports:download"}:
            assert answer.status_code == 404
        assert_reads(answer, reader)
        assert_no_values(answer.content.decode(), (*PATIENT_VALUES, DIAGNOSIS))
    with pytest.raises(PermissionDenied):
        selectors.version_facts(reader, issued.number)


def test_superuser_with_patient_grant_and_no_laboratory_role_cannot_read(
    client, make_user, issued, drafted
):
    reader = make_user("review-owner", is_staff=True, is_superuser=True, grant=True)
    client.force_login(reader)
    for route, key, status in [
        ("reports:sign", drafted.pk, 403),
        ("reports:version", issued.number, 404),
        ("reports:download", issued.number, 404),
    ]:
        answer = client.get(reverse(route, args=[key]))
        assert answer.status_code == status
        assert_reads(answer, reader)
        assert_no_values(answer.content.decode(), (*PATIENT_VALUES, DIAGNOSIS))


@pytest.mark.parametrize("group_grant", [False, True], ids=["expired-direct", "active-group"])
def test_grant_sources_decide_version_and_pdf_separately_from_draft_role(
    client, make_user, issued, drafted, group_grant
):
    reader = make_user("review-billing", "billing", grant=True)
    grant = end_grant(reader, PATIENT_CAPABILITY)
    if group_grant:
        group = Group.objects.create(name="Example report readers")
        group.permissions.add(grant)
        reader.groups.add(group)
    client.force_login(reader)
    version_url = reverse("reports:version", args=[issued.number])
    pdf_url = reverse("reports:download", args=[issued.number])
    target = ("reports.reportversion", issued.pk)
    digests = (ReportVersion.objects.get().content_sha256, ReportFile.objects.get().pdf_sha256)
    assert selectors.may_read_content(reader) is group_grant
    assert selectors.version_facts(reader, issued.number).checksums_shown is group_grant

    for route in ("cases:detail", "signout:case"):
        answer = client.get(reverse(route, args=[drafted.pk]))
        assert answer.status_code == 200
        body = answer.content.decode()
        assert version_url in body
        assert_no_values(body, (*PATIENT_VALUES, DIAGNOSIS, pdf_url, *digests))
        assert_reads(answer, reader, ("record", "cases.case", drafted.pk))

    sign_page = client.get(reverse("reports:sign", args=[drafted.pk]))
    assert sign_page.status_code == 403
    assert_reads(sign_page, reader)
    page = client.get(version_url)
    download = client.get(pdf_url)
    assert page.status_code == 200
    if group_grant:
        for value in (*PATIENT_VALUES, DIAGNOSIS, *digests, pdf_url):
            assert value in page.content.decode()
        assert download["Content-Type"] == "application/pdf" and download.status_code == 200
        assert_reads(page, reader, ("record", *target), ("revealed", *target))
        assert_reads(download, reader, ("file", *target))
    else:
        assert_no_values(page.content.decode(), (*PATIENT_VALUES, DIAGNOSIS, pdf_url, *digests))
        assert download.status_code == 403
        assert_reads(page, reader, ("record", *target))
        assert_reads(download, reader)


@pytest.mark.confirmation
def test_confirmed_sign_in_records_each_open_and_download_then_prompts_again(
    client, make_user, issued
):
    reader = make_user("review-confirmed", "supervisor", grant=True)
    RevealConfirmationRule.objects.update_or_create(
        pk=1, defaults={"first_reveal": True, "revision": 1}
    )
    page = reverse("reports:version", args=[issued.number])
    pdf = reverse("reports:download", args=[issued.number])
    confirm = reverse("account-confirm-reveal")
    target = ("reports.reportversion", issued.pk)

    def assert_prompted():
        pending = client.get(page)
        assert pending.status_code == 200 and confirm in pending.content.decode()
        assert_no_values(pending.content.decode(), (*PATIENT_VALUES, DIAGNOSIS))
        assert_reads(pending, reader, ("record", *target))
        redirected = client.get(pdf, headers={"Referer": page, "HX-Request": "true"})
        assert redirected.status_code == 204 and redirected["HX-Redirect"] == reverse(
            "account-confirm-reveal", query={"next": page}
        )
        assert_reads(redirected, reader)

    client.force_login(reader)
    assert_prompted()
    confirmed = client.post(confirm, {"next": page, "confirm_password": PASSWORD})
    assert confirmed.status_code == 302 and confirmed.url == page
    assert_reads(confirmed, reader)
    for _ in range(2):
        shown = client.get(page)
        assert shown.status_code == 200 and IDENTIFIER_VALUE in shown.content.decode()
        assert_reads(shown, reader, ("record", *target), ("revealed", *target))
        delivered = client.get(pdf)
        assert delivered.status_code == 200 and delivered["Content-Type"] == "application/pdf"
        assert_reads(delivered, reader, ("file", *target))
    client.logout()
    client.force_login(reader)
    assert_prompted()


def test_expired_signing_grant_is_rechecked_by_service(signer, drafted):
    claim = seen_by(signer, drafted)
    end_grant(signer, SIGN_OUT_CAPABILITY)
    with pytest.raises(PermissionDenied):
        sign(signer, drafted, seen=claim)
    assert nothing_signed()


def test_refused_second_factor_keeps_no_typed_or_patient_values_in_side_effects(
    client, signer, drafted, identified, caplog
):
    TOTP.activate(signer, generate_totp_secret())
    client.force_login(signer)
    url = reverse("reports:sign", args=[drafted.pk])
    secret_code = "unused-example-recovery-code-78124"
    with caplog.at_level(logging.INFO):
        response = client.post(
            url,
            {
                "seen": seen_by(signer, drafted),
                "confirm_password": PASSWORD,
                "confirm_code": secret_code,
            },
        )
    assert response.status_code == 200 and response.context["form"].has_error("confirm_code")
    assert_reads(response, signer, ("record", "cases.case", drafted.pk))
    assert nothing_signed()
    failure = SignInEvent.objects.get(user=signer, kind=SignInEvent.Kind.REAUTHENTICATION_FAILED)
    assert failure.factor == SignInFactor.SECOND_FACTOR
    assert not KeptDraft.objects.filter(user=signer).exists()
    assert not Notice.objects.exists()
    assert any(record.name == "pathology_lims.request" for record in caplog.records)
    for carried in (
        response.content.decode(),
        repr(dict(response.headers)),
        repr([str(message) for message in get_messages(response.wsgi_request)]),
        repr(dict(client.session)),
        repr(vars(failure)),
        caplog.text,
    ):
        assert_no_values(carried, (PASSWORD, secret_code, *PATIENT_VALUES))


def test_sign_out_sends_no_report_mail_or_marked_value_in_redirect_audit_or_logs(
    client, signer, drafted, identified, renderer, mailoutbox, caplog
):
    client.force_login(signer)
    with caplog.at_level(logging.INFO):
        response = client.post(
            reverse("reports:sign", args=[drafted.pk]),
            {"seen": seen_by(signer, drafted), "confirm_password": PASSWORD},
        )
    issued = ReportVersion.objects.get()
    assert response.status_code == 302 and response.url == reverse(
        "reports:version", args=[issued.number]
    )
    assert_reads(response, signer)
    assert not Notice.objects.exists() and not mailoutbox
    event = AuditEvent.objects.get(
        object_type="reports.reportversion", request_ref=response["X-Request-ID"]
    )
    digests = (issued.content_sha256, ReportFile.objects.get().pdf_sha256)
    for carried in (
        repr([str(message) for message in get_messages(response.wsgi_request)]),
        repr(dict(response.headers)),
        repr((event.before, event.after, event.reason)),
        caplog.text,
    ):
        assert_no_values(carried, (*PATIENT_VALUES, DIAGNOSIS, PASSWORD, *digests))


def test_metadata_answers_stay_within_the_case_selector_scope(issued, drafted, signer, monkeypatch):
    """The staff signer can read the issued facts. With an empty case scope there are no facts."""
    assert selectors.facts_by_pk(issued.pk, signer) == issued
    readable = selectors.readable_cases(signer)
    monkeypatch.setattr(selectors, "readable_cases", lambda reader: readable.none())
    assert selectors.case_versions(signer, drafted.pk) == []
    with pytest.raises((ReportVersion.DoesNotExist, PermissionDenied)):
        selectors.version_facts(signer, issued.number)
    with pytest.raises((ReportVersion.DoesNotExist, PermissionDenied)):
        selectors.facts_by_pk(issued.pk, signer)
