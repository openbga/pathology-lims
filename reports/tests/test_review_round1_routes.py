"""Staff and portal routes, release visibility and independent browser sessions. Synthetic data
(review round 1, the reviewer's module adopted)."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connections
from django.test import Client
from django.urls import reverse

from accounts.roles import ROLES, effective_roles
from accounts.tests.test_confirm_identity import code_for, with_authenticator
from cases.tests.conftest import PASSWORD
from clients.models import PortalAccess
from core.models import AccessRecord, AuditEvent, SignOff
from reports.models import ReportFile, ReportVersion
from reports.services import sign_out
from reports.tests.conftest import nothing_signed, sign, signed_in
from signout.permissions import can_read_drafts

pytestmark = pytest.mark.django_db(transaction=True)


def test_staff_and_portal_addresses_and_service_have_their_documented_audiences(
    make_user, clinic, clinic_site, signer, drafted, renderer
):
    sign_url = reverse("reports:sign", args=[drafted.pk])
    site_reader = make_user("synthetic-site-reader", client=clinic)
    grant = PortalAccess.objects.create(user=site_reader, client=clinic)
    grant.sites.add(clinic_site)
    users = [make_user("synthetic-" + role, role) for role in ROLES]
    excluded = [
        site_reader,
        make_user("synthetic-no-role", is_staff=True),
        make_user("synthetic-owner", is_staff=True, is_superuser=True),
        make_user("synthetic-inactive", "pathologist", is_active=False),
    ]
    for user in users + excluded:
        client = Client()
        client.force_login(user)
        page = client.get(sign_url)
        if user in users and can_read_drafts(effective_roles(user)):
            assert page.status_code == 200
            claim = page.context["preview"].seen
        else:
            assert page.status_code in (302, 403, 404)
            claim = ""
        response = client.post(sign_url, {"seen": claim, "confirm_password": PASSWORD})
        if page.status_code == 200:
            assert response.status_code == 200
            assert 'name="confirm_password"' not in response.content.decode()
        else:
            assert response.status_code in (302, 403, 404)
            assert not AccessRecord.objects.filter(request_ref=response["X-Request-ID"]).exists()
        with signed_in(user), pytest.raises((PermissionDenied, ValidationError)):
            sign_out(actor=user, case_id=drafted.pk, seen=claim, password=PASSWORD)
        assert nothing_signed()

    version = sign(signer, drafted)
    for user in users + excluded:
        client = Client()
        client.force_login(user)
        for route in ("reports:version", "reports:download"):
            url = reverse(route, args=[version.number])
            page = client.get(url)
            if user in users:
                assert page.status_code == (200 if route == "reports:version" else 403)
            else:
                assert page.status_code in (302, 403, 404)
            post = client.post(url)
            assert post.status_code in (302, 405)
            assert not AccessRecord.objects.filter(request_ref=post["X-Request-ID"]).exists()
        for route in ("cases:detail", "signout:case"):
            address = reverse(route, args=[drafted.pk])
            for send in (client.get, client.post):
                answer = send(address)
                if user in users and answer.status_code != 405:
                    assert answer.status_code == 200
                    assert version.number in answer.content.decode()
                else:
                    assert answer.status_code in (302, 403, 404, 405)
                    assert version.number not in answer.content.decode()
                assert "Zzcasefamily" not in answer.content.decode()
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )


def test_two_signed_in_sessions_submit_the_same_ready_case_once(signer, drafted, renderer):
    submit = Barrier(2)
    workers = []
    address = reverse("reports:sign", args=[drafted.pk])
    for _ in range(2):
        client = Client()
        client.force_login(signer)
        page = client.get(address)
        assert page.status_code == 200
        workers.append((client, page.context["preview"].seen))
    assert workers[0][0].session.session_key != workers[1][0].session.session_key

    def post(worker):
        client, claim = worker
        try:
            submit.wait(timeout=30)
            response = client.post(address, {"seen": claim, "confirm_password": PASSWORD})
            return response.status_code, response.get("Location")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(post, workers))
    # One signs; the other, refused because the case was signed meanwhile, is led to the issued
    # version too (SO05): both land on it.
    number = ReportVersion.objects.get().number
    assert answers == [(302, reverse("reports:version", args=[number]))] * 2
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )
    assert AuditEvent.objects.filter(action="report.signed_out").count() == 1


def test_one_authenticator_confirmation_is_consumed_after_a_stale_submission(
    client, signer, drafted, supervisor, pathologist_two
):
    from signout.services import assign_case

    secret = with_authenticator(signer)
    client.force_login(signer)
    url = reverse("reports:sign", args=[drafted.pk])
    original = client.get(url).context["preview"].seen
    for reviewer in (pathologist_two, signer):
        current = drafted.assignments.get(replaced_by__isnull=True)
        assign_case(
            actor=supervisor,
            case_id=drafted.pk,
            pathologist=reviewer.pk,
            seen=current.pk,
            reason="Synthetic shift handover.",
        )
    current_code = code_for(secret)
    posted = {"seen": original, "confirm_password": PASSWORD, "confirm_code": current_code}
    stale = client.post(url, posted)
    assert stale.status_code == 200 and stale.context["changed"] and nothing_signed()
    posted["seen"] = stale.context["preview"].seen
    retry = client.post(url, posted)
    assert retry.status_code == 200 and retry.context["form"].has_error("confirm_code")
    assert nothing_signed()
