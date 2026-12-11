"""Compare the diagnosis projections of the corrected pages and public read helpers."""

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.roles import ROLES
from clients.models import PortalAccess
from signout.models import DiagnosisRevision
from signout.selectors import case_drafts, draft_coverage, draft_history, draft_removal
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic case fixtures
from signout.tests.diagnosis_helpers import draft, remove

pytestmark = pytest.mark.django_db

READERS = {"admin", "supervisor", "pathologist", "pathologists_assistant", "assignee"}
CURRENT = "signout_diagnosis"
HISTORY = "signout_diagnosisrevision"
NARRATIVES = {"text", "microscopic", "comment"}
AUDIENCES = [
    *ROLES,
    "assignee",
    "roleless",
    "owner",
    "inactive",
    "organization",
    "site",
    "anonymous",
]


def actor_for(who, make_user, clinic, clinic_site, pathologist, grant):
    if who == "assignee":
        return pathologist
    if who in {"organization", "site"}:
        actor = make_user("verify-portal", client=clinic)
        entry = PortalAccess.objects.create(
            user=actor, client=clinic, whole_organization=who == "organization"
        )
        if who == "site":
            entry.sites.add(clinic_site)
        return actor
    if who == "anonymous":
        from django.contrib.auth.models import AnonymousUser

        return AnonymousUser()
    roles = [who] if who in ROLES else ["pathologist"] if who == "inactive" else []
    return make_user(
        "verify-reader",
        *roles,
        grant=grant,
        is_superuser=who == "owner",
        is_staff=who in {"owner", "roleless"},
        is_active=who != "inactive",
    )


def reads(captured, table, fields):
    # Test only which columns a SELECT requests. Never save query contents.
    return {
        field
        for query in captured.captured_queries
        for select, _, _ in [query["sql"].partition(" FROM ")]
        if select.lstrip().startswith("SELECT")
        for field in fields
        if f'"{table}"."{field}"' in select
    }


@pytest.mark.parametrize(
    ("who", "grant"),
    [(who, grant) for who in ROLES for grant in (False, True)]
    + [(who, False) for who in AUDIENCES if who not in ROLES],
)
def test_page_and_selector_projections_follow_the_reader(
    who, grant, client, make_user, clinic, clinic_site, pathologist, mine, ids
):
    gone = remove(pathologist, draft(pathologist, mine, ids[:1], "First synthetic entry."))
    current = draft(pathologist, mine, ids[1:], "Current synthetic entry.")
    actor = actor_for(who, make_user, clinic, clinic_site, pathologist, grant)
    if who != "anonymous":
        client.force_login(actor)
    may_read = who in READERS
    staff = may_read or who in ROLES
    for name in ("case", "preview", "diagnosis-new", "diagnosis-edit", "diagnosis-remove"):
        args = [mine.pk] + ([current.pk] if name in {"diagnosis-edit", "diagnosis-remove"} else [])
        url = reverse("signout:" + name, args=args)
        for method in ("get", "post"):
            with CaptureQueriesContext(connection) as captured:
                response = getattr(client, method)(url)
            if not may_read:
                assert not reads(captured, CURRENT, NARRATIVES), (who, grant, name, method)
                assert not reads(captured, HISTORY, NARRATIVES), (who, grant, name, method)
            if name == "preview":
                if may_read:
                    assert (
                        response.status_code == 200
                        and reads(captured, CURRENT, NARRATIVES) == NARRATIVES
                    )
                else:
                    assert response.status_code in {302, 403, 404}
                    assert not any(
                        f'FROM "{t}"' in q["sql"]
                        for t in (CURRENT, HISTORY, "signout_diagnosispart")
                        for q in captured.captured_queries
                    )
            if name == "case" and may_read:
                assert reads(captured, HISTORY, NARRATIVES) == NARRATIVES
            if name == "case" and staff:
                assert response.status_code == 200
    helpers = (
        ("current", lambda: case_drafts(actor, mine.pk)),
        ("history", lambda: draft_history(actor, mine.pk)),
        ("removal", lambda: draft_removal(actor, mine.pk, gone.pk)),
        ("coverage", lambda: draft_coverage(actor, mine.pk)),
    )
    for name, select in helpers:
        allowed = staff if name == "coverage" else may_read
        with CaptureQueriesContext(connection) as captured:
            if allowed:
                assert select()
            else:
                with pytest.raises(PermissionDenied):
                    select()
        if not allowed or name in {"coverage", "removal"}:
            assert not reads(captured, CURRENT, NARRATIVES)
            assert not reads(captured, HISTORY, NARRATIVES)
    assert DiagnosisRevision.objects.count() == 3


@pytest.mark.parametrize(
    "entry", ["case", "diagnosis-new", "diagnosis-edit", "diagnosis-remove", "selector"]
)
def test_coverage_only_requests_do_not_read_a_draft_revision(entry, billing, case, client):
    # Empty case: no draft or protected content is present. Revision counts are independent
    # of whether a part currently has a draft. The status-only contract only needs coverage.
    client.force_login(billing)
    with CaptureQueriesContext(connection) as captured:
        if entry == "selector":
            draft_coverage(billing, case.pk)
        else:
            args = [case.pk] + ([1] if entry in {"diagnosis-edit", "diagnosis-remove"} else [])
            url = reverse("signout:" + entry, args=args)
            if entry == "diagnosis-remove":
                client.post(url)
            else:
                client.get(url)
    assert not reads(captured, CURRENT, {"revision"}), (
        "Coverage requested the draft revision counter."
    )
