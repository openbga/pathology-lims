"""Public contract of the assignment queues and case pages. Synthetic fixtures only."""

from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, connections, transaction
from django.db.models import Q
from django.urls import reverse

from accounts.models import User
from accounts.roles import ROLES
from cases import status
from cases.tests.conftest import PASSWORD
from clients.models import PortalAccess
from core.models import AccessKind, AccessRecord, AuditEvent, RevealConfirmationRule
from signout import views
from signout.models import Assignment
from signout.selectors import (
    READY,
    assignment_history,
    unassigned_cases,
    worklist_cases,
    worklist_pathologists,
)
from signout.services import assign_case, take_case
from signout.tests.helpers import page_cases

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "audience", [*ROLES, "no_role", "owner", "inactive", "organization", "site"]
)
def test_page_and_service_contract(
    audience, client, make_user, clinic, clinic_site, case, pathologist
):
    if audience in ("organization", "site"):
        reader = make_user("review-portal", client=clinic)
        access = PortalAccess.objects.create(
            user=reader, client=clinic, whole_organization=audience == "organization"
        )
        if audience == "site":
            access.sites.add(clinic_site)
    else:
        roles = [audience] if audience in ROLES else []
        if audience == "inactive":
            roles = ["supervisor"]
        reader = make_user(
            "review-reader",
            *roles,
            is_superuser=audience == "owner",
            is_staff=audience in {"owner", "no_role"},
            is_active=audience != "inactive",
        )
    client.force_login(reader)
    assigns = audience in ("admin", "supervisor", "pathologists_assistant")
    takes = audience == "pathologist"
    lists = assigns or takes
    opens = audience in ROLES
    case_notes = AccessRecord.objects.filter(
        account_id=reader.pk,
        object_type="cases.case",
        object_id=str(case.pk),
        kind=AccessKind.RECORD,
    )
    for route, allowed in (
        ("worklist", lists),
        ("unassigned", lists),
        ("case", opens),
        ("assign", assigns),
        ("take", takes),
        ("take-now", takes),
    ):
        url = reverse(
            "signout:" + route, args=[] if route in ("worklist", "unassigned") else [case.pk]
        )
        for method in ("get", "post"):
            before = case_notes.count()
            # The edit form POST omits its required original-state field. An allowed
            # reader gets their form back; this matrix must not make an assignment.
            response = getattr(client, method)(url)
            if route == "take-now" and method == "get":
                assert response.status_code in (302, 405)
            elif allowed and route == "take-now":
                assert response.status_code == 302
                assert response.url == reverse("signout:case", args=[case.pk])
            elif allowed:
                assert response.status_code == 200, (route, method)
            else:
                assert response.status_code in (302, 403, 404), (audience, route, method)
                assert case.number not in response.content.decode()
            expected_read = allowed and route in ("case", "assign", "take")
            assert case_notes.count() - before == int(expected_read), (audience, route, method)
            if opens:
                assert "no-store" in response.headers["Cache-Control"]
    if not assigns:
        with pytest.raises(PermissionDenied):
            assign_case(actor=reader, case_id=case.pk, pathologist=pathologist.pk, seen=None)
    if not takes:
        with pytest.raises(PermissionDenied):
            take_case(actor=reader, case_id=case.pk, seen=None)
    assert not Assignment.objects.exists()
    assert not AuditEvent.objects.filter(object_type="signout.assignment").exists()


@pytest.mark.confirmation
def test_first_reveal_from_the_worklist(client, viewer_pathologist, ready_case, patient):
    viewer = viewer_pathologist
    take_case(actor=viewer, case_id=ready_case.pk, seen=None)
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True, revision=1)
    login = client.post(reverse("account_login"), {"login": viewer.username, "password": PASSWORD})
    assert login.status_code == 302
    page = reverse("signout:worklist")
    address = reverse("patients:reveal", args=[patient.pk, "name"])
    initial = client.get(page)
    assert address in initial.content.decode()
    assert patient.family_name not in initial.content.decode()
    records = AccessRecord.objects.filter(account=viewer, kind=AccessKind.REVEALED)
    before = client.post(
        address, headers={"HX-Request": "true", "HX-Current-URL": "http://testserver" + page}
    )
    confirm = reverse("account-confirm-reveal")
    assert before.status_code == 204
    assert before["HX-Redirect"] == confirm + "?" + urlencode({"next": page})
    assert not records.exists()
    assert client.post(confirm, {"next": page, "confirm_password": PASSWORD}).url == page
    shown = client.post(address)
    assert shown.status_code == 200 and patient.family_name in shown.content.decode()
    assert "no-store" in shown["Cache-Control"] and records.count() == 1


@pytest.mark.parametrize("failure", ["render", "access_write"])
def test_read_record_and_case_answer_succeed_together(
    client, supervisor, ready_case, failure, monkeypatch
):
    client.force_login(supervisor)
    client.raise_request_exception = False

    def unavailable(*args, **kwargs):
        raise RuntimeError("Synthetic failure before the response is sent")

    if failure == "render":
        monkeypatch.setattr(views, "render", unavailable)
    else:
        monkeypatch.setattr(AccessRecord.objects, "bulk_create", unavailable)
    page = client.get(reverse("signout:case", args=[ready_case.pk]))
    assert page.status_code == 500
    assert ready_case.number not in page.content.decode()
    assert not AccessRecord.objects.filter(account=supervisor, kind=AccessKind.RECORD).exists()


@pytest.mark.parametrize("invalid", ["staff", "portal", "absent"])
def test_supervisor_worklist_rejects_ineligible_choices(
    client, make_user, clinic, supervisor, invalid
):
    choices = {
        "staff": supervisor.pk,
        "portal": make_user("review-portal-choice", client=clinic).pk,
        "absent": 987654321,
    }
    client.force_login(supervisor)
    response = client.get(reverse("signout:worklist"), {"pathologist": choices[invalid]})
    assert response.status_code == 200
    assert "pathologist" in response.context["filter_form"].errors
    assert page_cases(response) == []


@pytest.mark.parametrize("change", ["active", "role"])
def test_restored_assignee_leaves_unassigned_but_stays_on_worklist(
    supervisor, pathologist, ready_case, change
):
    item = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    group = Group.objects.get(name="pathologist")
    for available in (False, True):
        if change == "active":
            pathologist.is_active = available
            pathologist.save(update_fields=["is_active"])
        elif available:
            pathologist.groups.add(group)
        else:
            pathologist.groups.remove(group)
        assert worklist_cases(supervisor, pathologist.pk, READY).count() == 1
        assert unassigned_cases(supervisor, READY).count() == int(not available)
        assert worklist_pathologists().filter(pk=pathologist.pk).exists()
        history = assignment_history(supervisor, ready_case.pk)
        assert [(a.pk, a.current, a.pathologist_able) for a in history] == [
            (item.pk, True, available)
        ]


def test_former_pathologist_with_only_a_closed_case_leaves_picker(
    supervisor, pathologist, ready_case
):
    take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    pathologist.groups.remove(Group.objects.get(name="pathologist"))
    previous = status.STAGES[:]
    try:
        status.register_stage("review_complete_test", "Complete (test)", Q(pk=ready_case.pk))
        assert worklist_cases(supervisor, pathologist.pk).count() == 0
        assert unassigned_cases(supervisor).count() == 0
        assert not worklist_pathologists().filter(pk=pathologist.pk).exists()
    finally:
        status.STAGES[:] = previous


def test_closed_case_does_not_direct_supervisor_to_unassigned(
    client, supervisor, pathologist, ready_case
):
    take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    pathologist.is_active = False
    pathologist.save(update_fields=["is_active"])
    previous = status.STAGES[:]
    try:
        status.register_stage("review_complete_test", "Complete (test)", Q(pk=ready_case.pk))
        client.force_login(supervisor)
        assert page_cases(client.get(reverse("signout:unassigned"))) == []
        result = client.get(reverse("signout:case", args=[ready_case.pk]))
        assert result.status_code == 200
        assert (
            "The case is on the unassigned list until it is reassigned."
            not in result.content.decode()
        )
    finally:
        status.STAGES[:] = previous


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_database_preserves_assignment_written_by_the_service(pathologist, ready_case, operation):
    first = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    statement = {
        "update": "UPDATE signout_assignment SET reason = 'Changed' WHERE id = %s",
        "delete": "DELETE FROM signout_assignment WHERE id = %s",
    }[operation]
    with pytest.raises(DatabaseError, match="kept as recorded"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(statement, [first.pk])
    assert Assignment.objects.get(pk=first.pk).reason == ""


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("method", ["get", "post"])
def test_reassignment_form_uses_one_reading_for_its_note_and_its_choices(
    client, supervisor, ready_case, pathologist, pathologist_two, monkeypatch, method
):
    from django.test.html import parse_html

    pathologist.first_name = "Cameron"
    pathologist.last_name = "Firstexample"
    pathologist.save(update_fields=["first_name", "last_name"])
    first = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    client.force_login(supervisor)
    original_render = views.render

    def change_display_name():
        try:
            User.objects.filter(pk=pathologist.pk).update(last_name="Secondexample")
        finally:
            connections.close_all()

    def render_after_rename(request, template, context):
        # The concurrent edit is just a display-name change. Assignment and roles stay the same.
        with ThreadPoolExecutor(max_workers=1) as worker:
            worker.submit(change_display_name).result(timeout=15)
        return original_render(request, template, context)

    monkeypatch.setattr(views, "render", render_after_rename)
    url = reverse("signout:assign", args=[ready_case.pk])
    if method == "get":
        response = client.get(url)
    else:
        response = client.post(
            url, {"seen": first.pk, "pathologist": pathologist_two.pk, "reason": ""}
        )
    assert response.status_code == 200
    body = str(parse_html(response.content.decode()))
    names = ("Cameron Firstexample", "Cameron Secondexample")
    assert sum(name in body for name in names) == 1, {
        "note": response.context["note"],
        "new_name_also_rendered": names[1] in body,
    }
