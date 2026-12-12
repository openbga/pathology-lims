"""Independent page, service, identity reveal and access-record contracts. Synthetic fixtures."""

from urllib.parse import urlencode

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import ROLES
from cases.tests.conftest import PASSWORD
from clients.models import PortalAccess
from core.models import AccessKind, AccessRecord, RevealConfirmationRule
from signout import diagnosis_views
from signout.models import DiagnosisRevision
from signout.selectors import case_drafts, draft_history
from signout.tests.diagnosis_helpers import *  # noqa: F403 - shared synthetic case fixtures
from signout.tests.diagnosis_helpers import change, draft, post_diagnosis, remove

pytestmark = pytest.mark.django_db
READERS = {"supervisor", "pathologist", "pathologists_assistant", "admin", "writer"}
MARKERS = ("Synthetic review wording.", "Synthetic microscopy wording.", "Synthetic note wording.")


def page(route, case, saved=None):
    args = [case.pk] if saved is None else [case.pk, saved.pk]
    return reverse("signout:" + route, args=args)


@pytest.mark.parametrize(
    "audience", [*ROLES, "writer", "roleless", "superuser", "inactive", "organization", "site"]
)
def test_all_diagnosis_addresses_and_services(
    audience, client, make_user, clinic, clinic_site, mine, pathologist, ids
):
    saved = draft(
        pathologist, mine, ids[:1], MARKERS[0], microscopic=MARKERS[1], comment=MARKERS[2]
    )
    if audience == "writer":
        actor = pathologist
    elif audience in {"organization", "site"}:
        actor = make_user("review-portal", client=clinic)
        access = PortalAccess.objects.create(
            user=actor, client=clinic, whole_organization=audience == "organization"
        )
        if audience == "site":
            access.sites.add(clinic_site)
    else:
        roles = [audience] if audience in ROLES else []
        if audience == "inactive":
            roles = ["pathologist"]
        actor = make_user(
            "review-reader",
            *roles,
            is_superuser=audience == "superuser",
            is_staff=audience in {"superuser", "roleless"},
            is_active=audience != "inactive",
            grant=audience == "cytotechnologist",
        )
    client.force_login(actor)
    notes = AccessRecord.objects.filter(
        account=actor, kind=AccessKind.RECORD, object_type="cases.case", object_id=str(mine.pk)
    )
    opens = audience in ROLES or audience == "writer"
    for route in ("case", "preview", "diagnosis-new", "diagnosis-edit", "diagnosis-remove"):
        url = page(route, mine, saved if route in {"diagnosis-edit", "diagnosis-remove"} else None)
        for method in ("get", "post"):
            before = notes.count()
            response = (
                post_diagnosis(client, url)
                if method == "post" and route in {"diagnosis-new", "diagnosis-edit"}
                else getattr(client, method)(url)
            )
            body = response.content.decode()
            if route == "case" and opens or route == "preview" and audience in READERS:
                assert response.status_code == 200, (audience, route, method)
                if audience in READERS:
                    assert all(marker in body for marker in MARKERS)
                else:
                    assert "A diagnosis is being drafted" in body
            elif route in {"diagnosis-new", "diagnosis-edit"} and audience == "writer":
                assert response.status_code == 200
            elif route == "diagnosis-remove" and method == "get" and audience == "writer":
                # Round 2 (D17): a GET is the confirmation page, for the case's pathologist only.
                assert response.status_code == 200
            else:
                assert response.status_code in {302, 403, 404}, (audience, route, method)
            if audience not in READERS or response.status_code != 200:
                assert all(marker not in body for marker in MARKERS)
            assert notes.count() - before == int(response.status_code == 200)
            if opens:
                assert "no-store" in response.headers["Cache-Control"]
    if audience in {"site", "organization"}:
        portal = client.get(reverse("portal:home"))
        assert portal.status_code == 200
        assert not any(marker in portal.content.decode() for marker in MARKERS)
    if audience != "writer":
        for action in (
            lambda: draft(actor, mine, ids[1:]),
            lambda: change(actor, saved, ids),
            lambda: remove(actor, saved),
        ):
            with pytest.raises((PermissionDenied, ValidationError)):
                action()
    saved.refresh_from_db()
    assert saved.text == MARKERS[0] and saved.revision == 1 and saved.removed_at is None
    assert DiagnosisRevision.objects.count() == 1


@pytest.mark.parametrize("entry", ["current", "history", "case", "preview", "diagnosis-new"])
def test_status_only_read_does_not_fetch_narrative_columns(entry, billing, case, client):
    # Empty diagnosis tables let the test inspect column selection without reading any narrative.
    client.force_login(billing)
    with CaptureQueriesContext(connection) as captured:
        if entry in {"current", "history"}:
            selector = case_drafts if entry == "current" else draft_history
            try:
                assert not list(selector(billing, case.pk))
            except PermissionDenied:
                pass
        else:
            response = client.get(page(entry, case))
            assert (
                response.status_code == {"case": 200, "preview": 403, "diagnosis-new": 302}[entry]
            )
    columns = {
        (table, field)
        for table in ("signout_diagnosis", "signout_diagnosisrevision")
        for field in ("text", "microscopic", "comment")
        if any(f'"{table}"."{field}"' in query["sql"] for query in captured.captured_queries)
    }
    assert not columns, (
        f"Status-only reading selected restricted narrative columns: {sorted(columns)}"
    )


@pytest.mark.confirmation
@pytest.mark.parametrize("route", ["case", "preview"])
def test_first_name_reveal_requires_confirmation_and_records_only_the_answer(
    route, client, supervisor, plain_assistant, mine, patient
):
    url = page(route, mine)
    reveal = reverse("patients:reveal", args=[patient.pk, "name"])
    client.force_login(plain_assistant)
    first = client.get(url)
    assert first.status_code == 200 and reveal not in first.content.decode()
    assert client.post(reveal).status_code == 403
    assert not AccessRecord.objects.filter(
        account=plain_assistant, kind=AccessKind.REVEALED
    ).exists()
    client.logout()
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    assert (
        client.post(
            reverse("account_login"), {"login": supervisor.username, "password": PASSWORD}
        ).status_code
        == 302
    )
    initial = client.get(url)
    assert (
        reveal in initial.content.decode() and patient.family_name not in initial.content.decode()
    )
    assert "no-store" in initial["Cache-Control"]
    records = AccessRecord.objects.filter(account=supervisor, kind=AccessKind.REVEALED)
    pending = client.post(
        reveal, headers={"HX-Request": "true", "HX-Current-URL": "http://testserver" + url}
    )
    confirm = reverse("account-confirm-reveal")
    assert pending.status_code == 204 and pending["HX-Redirect"] == confirm + "?" + urlencode(
        {"next": url}
    )
    assert not records.exists()
    assert client.post(confirm, {"next": url, "confirm_password": PASSWORD}).url == url
    for count in (1, 2):
        shown = client.post(reveal)
        assert shown.status_code == 200 and patient.family_name in shown.content.decode()
        assert "no-store" in shown["Cache-Control"] and records.count() == count


@pytest.mark.parametrize("failure", ["render", "access_write"])
@pytest.mark.parametrize("route", ["diagnosis-new", "diagnosis-edit", "preview"])
def test_answer_and_access_record_succeed_together(
    client, failure, route, mine, pathologist, ids, monkeypatch, settings
):
    saved = draft(pathologist, mine, ids[:1])
    client.force_login(pathologist)
    client.raise_request_exception = False
    settings.DEBUG = False

    def unavailable(*args, **kwargs):
        raise RuntimeError("Synthetic rendering or access record failure")

    target, name = (
        (diagnosis_views, "render")
        if failure == "render"
        else (AccessRecord.objects, "bulk_create")
    )
    monkeypatch.setattr(target, name, unavailable)
    response = client.get(page(route, mine, saved if route == "diagnosis-edit" else None))
    assert response.status_code == 500 and mine.number not in response.content.decode()
    assert not AccessRecord.objects.filter(account=pathologist, kind=AccessKind.RECORD).exists()
