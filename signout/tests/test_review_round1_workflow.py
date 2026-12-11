"""Assignment workflow checks using synthetic records and the normal Django entry points."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Barrier

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.urls import reverse

from core.models import AuditEvent
from signout import services
from signout.models import Assignment
from signout.tests.conftest import *  # noqa: F403 - the candidate's synthetic fixtures

pytestmark = pytest.mark.django_db


def assignment_events():
    return AuditEvent.objects.filter(object_type="signout.assignment")


@pytest.mark.parametrize("page_name", ["assign", "take"])
def test_first_form_reports_an_intervening_assignment(
    client, case, supervisor, pathologist, pathologist_two, page_name
):
    reader = supervisor if page_name == "assign" else pathologist_two
    client.force_login(reader)
    url = reverse(f"signout:{page_name}", args=[case.pk])
    page = client.get(url)
    assert page.status_code == 200
    original = page.context["form"]
    expected = {"seen", "pathologist"} if page_name == "assign" else {"seen"}
    assert set(original.fields) == expected
    posted = {field.html_name: field.value() for field in original}
    if page_name == "assign":
        posted["pathologist"] = str(pathologist_two.pk)
    posted["csrfmiddlewaretoken"] = str(page.context["csrf_token"])

    intervening = services.take_case(actor=pathologist, case_id=case.pk, seen=None)
    response = client.post(url, posted)
    assert response.status_code == 200
    assert list(Assignment.objects.filter(case=case)) == [intervening]
    assert assignment_events().count() == 1
    redrawn = response.context["form"]
    assert str(redrawn["seen"].value()) == str(intervening.pk)
    assert "reason" in redrawn.fields
    if page_name == "assign":
        assert str(redrawn["pathologist"].value()) == str(pathologist_two.pk)
    warning = " ".join(redrawn.non_field_errors())
    assert "changed after this page was drawn" in warning
    assert pathologist.get_username() in warning


@pytest.mark.parametrize("replacing", [False, True], ids=["first", "replacement"])
def test_history_and_audit_agree_when_an_assigner_assigns_to_themselves(
    client, case, supervisor, pathologist, make_user, replacing
):
    reviewer = make_user("review-dual-role", "supervisor", "pathologist")
    previous = None
    if replacing:
        previous = services.assign_case(
            actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None
        )
    client.force_login(reviewer)
    data = {"pathologist": reviewer.pk, "seen": previous.pk if previous else 0}
    if replacing:
        data["reason"] = "Covering this worklist."
    response = client.post(reverse("signout:assign", args=[case.pk]), data, follow=True)
    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == reverse("signout:case", args=[case.pk])
    current = response.context["current"]
    assert current.pathologist_pk == reviewer.pk
    assert current.sequence == (2 if replacing else 1)
    event = assignment_events().get(object_id=str(current.pk))
    assert event.actor_id == reviewer.pk

    if current.taken:
        title = "Taken over by" if replacing else "Taken by"
        expected_action = "case.taken_over" if replacing else "case.taken"
    else:
        title = "Reassigned to" if replacing else "Assigned to"
        expected_action = "case.reassigned" if replacing else "case.assigned"
    assert f"{title} {reviewer.username}" in response.content.decode()
    assert event.action == expected_action


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE"])
@pytest.mark.parametrize("pair", ["assign/assign", "replace/replace", "assign/take"])
def test_two_writers_respect_the_transaction_isolation(
    case, supervisor, assistant, pathologist, pathologist_two, make_user, level, pair
):
    previous = None
    if pair == "replace/replace":
        first_holder = make_user("review-first-holder", "pathologist")
        previous = services.assign_case(
            actor=supervisor, case_id=case.pk, pathologist=first_holder, seen=None
        )
    existing_events = list(assignment_events().values_list("pk", flat=True))
    claim = {
        "case_id": case.pk,
        "seen": previous.pk if previous else None,
        "reason": "Workload adjustment." if previous else "",
    }
    first = partial(services.assign_case, actor=supervisor, pathologist=pathologist, **claim)
    if pair == "assign/take":
        second = partial(services.take_case, actor=pathologist_two, **claim)
    else:
        second = partial(
            services.assign_case, actor=assistant, pathologist=pathologist_two, **claim
        )
    start = Barrier(2)

    def submit(change):
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
                    cursor.execute("SET LOCAL statement_timeout = '15s'")
                start.wait(timeout=15)
                try:
                    made = change()
                except ValidationError as refusal:
                    return None, " ".join(refusal.messages)
                return made.pk, ""
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = [workers.submit(submit, change) for change in (first, second)]
        outcomes = [result.result(timeout=35) for result in pending]

    saved = [pk for pk, _ in outcomes if pk is not None]
    errors = [message for pk, message in outcomes if pk is None]
    chain = list(Assignment.objects.filter(case=case).order_by("sequence"))
    new_events = assignment_events().exclude(pk__in=existing_events)
    if level != "READ COMMITTED":
        assert saved == []
        assert len(errors) == 2 and all("READ COMMITTED" in message for message in errors)
        assert chain == ([previous] if previous else [])
        assert not new_events.exists()
        return
    assert len(saved) == 1
    assert len(errors) == 1 and "changed after this page was drawn" in errors[0]
    assert [row.pk for row in chain] == ([previous.pk] if previous else []) + saved
    assert chain[-1].replaces_id == claim["seen"]
    assert new_events.get().object_id == str(saved[0])


@pytest.mark.parametrize("replacing", [False, True], ids=["assign", "take-over"])
def test_failed_audit_insert_rolls_back_the_assignment(
    case, supervisor, pathologist, pathologist_two, monkeypatch, replacing
):
    previous = None
    if replacing:
        previous = services.assign_case(
            actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None
        )
    original_events = list(assignment_events().values_list("pk", flat=True))

    def fail_insert(**fields):
        assert fields["object_type"] == "signout.assignment"
        assert Assignment.objects.filter(pk=fields["object_id"], case=case).exists()
        raise IntegrityError("Synthetic audit write failure")

    monkeypatch.setattr(AuditEvent.objects, "create", fail_insert)
    with pytest.raises(IntegrityError, match="Synthetic audit write failure"):
        if replacing:
            services.take_case(
                actor=pathologist_two, case_id=case.pk, seen=previous.pk, reason="Coverage."
            )
        else:
            services.assign_case(
                actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None
            )
    assert list(Assignment.objects.filter(case=case)) == ([previous] if previous else [])
    assert list(assignment_events().values_list("pk", flat=True)) == original_events
