"""Third verification of A17 (2026-12-10): the reviewer's checks that still apply once the service
decides alone whom a refusal may name (rules (a) and (b), signout.services._check_pathologist). A
malformed recipient gets the same generic refusal from the form and from the service (A21); a
former holder is named only for an assignment of a case the actor can read. Synthetic data only."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.urls import reverse

from cases import selectors as case_selectors
from core.models import AuditEvent
from signout.models import Assignment
from signout.services import _named_in_assignment, assign_case, take_case
from signout.tests.conftest import *  # noqa: F403 - include accession and assignment fixtures

GENERIC = "Choose an active account that holds the Pathologist role."


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["supervisor", "plain_assistant"])
@pytest.mark.parametrize("value", ["not-a-number", "-1", str(2**63)])
def test_malformed_recipient_uses_the_same_refusal_in_both_entry_points(
    request, role, client, case, pathologist, value
):
    actor = request.getfixturevalue(role)
    first = take_case(actor=pathologist, case_id=case.pk, seen=None)
    client.force_login(actor)
    url = reverse("signout:assign", args=[case.pk])
    baseline = AuditEvent.objects.filter(object_type="signout.assignment").count()
    response = client.post(
        url, {"seen": first.pk, "pathologist": value, "reason": "Synthetic cover."}
    )
    assert response.status_code == 200
    assert list(response.context["form"]["pathologist"].errors) == [GENERIC]
    assert response.context["form"]["reason"].value() == "Synthetic cover."
    direct_value = 2**63 if value == str(2**63) else value
    with pytest.raises(ValidationError) as exc:
        assign_case(
            actor=actor,
            case_id=case.pk,
            pathologist=direct_value,
            seen=first.pk,
            reason="Synthetic cover.",
        )
    assert list(Assignment.objects.filter(case=case)) == [first]
    assert AuditEvent.objects.filter(object_type="signout.assignment").count() == baseline
    assert exc.value.message_dict == {"pathologist": [GENERIC]}


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["supervisor", "plain_assistant"])
def test_former_holder_must_have_history_in_the_canonical_readable_set(
    request, role, case, another_case, pathologist, pathologist_two, monkeypatch
):
    actor = request.getfixturevalue(role)
    first = take_case(actor=pathologist, case_id=another_case.pk, seen=None)
    take_case(actor=pathologist_two, case_id=another_case.pk, seen=first.pk, reason="Rotation.")
    pathologist.groups.remove(Group.objects.get(name="pathologist"))
    readable = case_selectors.readable_cases(actor)
    assert _named_in_assignment(pathologist.pk, actor)
    selected = []

    def only_this_case(reader):
        selected.append(reader.pk)
        return readable.filter(pk=case.pk)

    monkeypatch.setattr(case_selectors, "readable_cases", only_this_case)
    assert not _named_in_assignment(pathologist.pk, actor)
    assert selected == [actor.pk]
