"""Second-round sign-out verification using synthetic cases through ordinary entry points (review
round 2, the reviewer's module adopted; SO09: the release notice shows the issued time)."""

import json
import re
from importlib import import_module
from unittest.mock import patch

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from accounts.roles import ROLES
from clients.models import PortalAccess
from core.models import AccessKind, AccessRecord
from reports import content
from reports.models import ReportVersion
from reports.tests.conftest import IDENTIFIER_VALUE, nothing_signed, seen_by, sign

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("renderer")]


def test_signed_case_redirect_and_version_for_each_audience(
    signer, drafted, identified, make_user, clinic, clinic_site
):
    issued = sign(signer, drafted)
    sign_url = reverse("reports:sign", args=[drafted.pk])
    version_url = reverse("reports:version", args=[issued.number])
    draft_readers = {"admin", "pathologist", "pathologists_assistant", "supervisor"}
    accounts = [(signer, True, True, False)]
    for role in ROLES:
        for grant in (False, True):
            account = make_user(f"review-{role}-{int(grant)}", role, grant=grant)
            accounts.append((account, role in draft_readers, True, grant))
    for scope in ("site", "organization"):
        portal = make_user(f"review-{scope}", client=clinic)
        access = PortalAccess.objects.create(user=portal, client=clinic)
        if scope == "site":
            access.sites.add(clinic_site)
        accounts.append((portal, False, False, False))
    accounts.extend(
        (user, False, False, False)
        for user in (
            make_user("review-no-role", is_staff=True),
            make_user("review-superuser", is_staff=True, is_superuser=True),
            make_user("review-inactive", "pathologist", is_active=False),
            None,
        )
    )
    for user, redirect_to_version, can_see_facts, can_see_content in accounts:
        browser = Client()
        if user is not None:
            browser.force_login(user)
        with patch("reports.views.sign_out", side_effect=AssertionError("Asked to sign again")):
            for submit in (browser.get, browser.post):
                answer = submit(sign_url)
                if redirect_to_version:
                    assert (answer.status_code, answer.url) == (302, version_url), user
                else:
                    assert answer.status_code in (302, 403, 404), user
                    assert answer.get("Location") != version_url, user
                assert not AccessRecord.objects.filter(request_ref=answer["X-Request-ID"]).exists()
        page = browser.get(version_url)
        notes = AccessRecord.objects.filter(request_ref=page["X-Request-ID"])
        if can_see_facts:
            assert page.status_code == 200, user
            assert bool(page.context["doc"]) == can_see_content, user
            assert (IDENTIFIER_VALUE in page.content.decode()) == can_see_content, user
            assert notes.filter(kind=AccessKind.REVEALED).count() == int(can_see_content), user
        else:
            assert page.status_code in (302, 403, 404), user
            assert not notes.exists()
    assert ReportVersion.objects.count() == 1


def test_release_notice_keeps_the_issued_time_after_a_zone_change(client, signer, drafted):
    with override_settings(TIME_ZONE="America/New_York"):
        issued = sign(signer, drafted)
    stored = ReportVersion.objects.with_content().get(pk=issued.pk)
    recorded = content.laboratory_display(json.loads(stored.content)["signature"]["signed_at"])
    client.force_login(signer)
    with override_settings(TIME_ZONE="Pacific/Auckland"), timezone.override("Pacific/Auckland"):
        pathologist = client.get(reverse("signout:case", args=[drafted.pk]))
    words = " ".join(strip_tags(pathologist.content.decode()).split())
    notice = re.search(r"Signed out by .*? at (.*?): report", words)
    assert notice is not None and pathologist.status_code == 200
    assert recorded.split(" (")[0] in notice.group(1), (recorded, notice.group(1))


@pytest.mark.parametrize(
    ("module", "owner", "method"),
    [
        ("reports.services", None, "render_pdf"),
        ("reports.models", "Report.objects", "create"),
        ("reports.services", "signoffs", "sign"),
        ("reports.models", "ReportVersion.objects", "create"),
        ("reports.models", "ReportFile.objects", "create"),
        ("reports.services", None, "record_event"),
        ("reports.services", None, "facts_by_pk"),
    ],
)
def test_failure_after_each_issuance_step_rolls_back_and_allows_retry(
    signer, drafted, module, owner, method
):
    target = import_module(module)
    if owner:
        for component in owner.split("."):
            target = getattr(target, component)
    real = getattr(target, method)
    claim = seen_by(signer, drafted)

    def fail_after(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("Synthetic interruption after issuance step")

    with patch.object(target, method, side_effect=fail_after):
        with pytest.raises(RuntimeError, match="Synthetic interruption"):
            sign(signer, drafted, seen=claim)
    assert nothing_signed()
    issued = sign(signer, drafted, seen=claim)
    assert ReportVersion.objects.get().pk == issued.pk
