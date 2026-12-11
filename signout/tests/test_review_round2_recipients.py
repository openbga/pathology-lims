"""Fix verification of review round 1 (2026-12-10), A17: who a refused assignment names. A
refusal names an account only when the assignment pages show it already: it holds the Pathologist
role now, or it is the pathologist of an assignment the actor can read. Every other id gets one
generic refusal, the same on the form and from the service, so the answer tells none of them apart.
Synthetic data only."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import AuditEvent
from signout.models import Assignment
from signout.selectors import pathologists, worklist_pathologists
from signout.services import _check_pathologist, assign_case, take_case
from signout.tests.conftest import *  # noqa: F403 - include accession and assignment fixtures

pytestmark = pytest.mark.django_db

GENERIC = "Choose an active account that holds the Pathologist role."
NAME = "Quinn Recipientexample"

# kind: (how the recipient is made, whether a refusal may name them, the expected wording)
KINDS = {
    # Holds the Pathologist role and was offered; deactivated since the page was drawn.
    "pathologist_deactivated": (True, "{generic} {name}'s account is inactive."),
    # Was assigned a case before (a stored fact), then lost the role.
    "assigned_then_lost_role": (True, "{generic} {name} does not hold it now."),
    # Was assigned a case before, then lost the role and was deactivated.
    "assigned_then_left": (True, "{generic} {name}'s account is inactive."),
    # Lost the role without ever being assigned a case.
    "lost_role_never_assigned": (False, "{generic}"),
    # Staff who never were pathologists, active or not.
    "other_staff_active": (False, "{generic}"),
    "other_staff_inactive": (False, "{generic}"),
    # A client portal account, an id that names no account, a value that is no id at all.
    "portal": (False, "{generic}"),
    "missing": (False, "{generic}"),
    "malformed": (False, "{generic}"),
}


def _recipient(kind, make_user, clinic, supervisor, another_case):
    if kind == "missing":
        return 8_700_007
    if kind == "malformed":
        return "12abc"
    roles = ["billing"] if kind.startswith("other_staff") else ["pathologist"]
    person = make_user(
        "recipient-" + kind.replace("_", "-"),
        *([] if kind == "portal" else roles),
        first_name="Quinn",
        last_name="Recipientexample",
        client=clinic if kind == "portal" else None,
    )
    if kind.startswith("assigned_then"):
        assign_case(actor=supervisor, case_id=another_case.pk, pathologist=person.pk, seen=None)
    if kind in ("assigned_then_lost_role", "assigned_then_left", "lost_role_never_assigned"):
        person.groups.remove(Group.objects.get(name="pathologist"))
    if kind in ("pathologist_deactivated", "assigned_then_left", "other_staff_inactive"):
        person.is_active = False
        person.save(update_fields=["is_active"])
    return person.pk


@pytest.mark.parametrize("actor_fixture", ["supervisor", "plain_assistant"])
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_refusal_names_only_a_pathologist_the_pages_show(
    request,
    client,
    actor_fixture,
    kind,
    make_user,
    clinic,
    supervisor,
    pathologist,
    case,
    another_case,
):
    actor = request.getfixturevalue(actor_fixture)
    first = take_case(actor=pathologist, case_id=case.pk, seen=None)
    recipient = _recipient(kind, make_user, clinic, supervisor, another_case)
    named, wording = KINDS[kind]
    expected = wording.format(generic=GENERIC, name=NAME)
    events = AuditEvent.objects.filter(object_type="signout.assignment").count()
    chains = list(Assignment.objects.order_by("pk").values_list("pk", flat=True))
    reason = "Covering the afternoon list."

    client.force_login(actor)
    url = reverse("signout:assign", args=[case.pk])
    drawn = client.get(url).context["form"]  # the recipient as made is not offered
    response = client.post(
        url,
        {"seen": first.pk, "pathologist": recipient, "reason": reason, "offered": drawn.offered},
    )
    assert response.status_code == 200
    form = response.context["form"]
    assert list(form["pathologist"].errors) == [expected]
    assert form["reason"].value() == reason
    assert (NAME in response.content.decode()) == named

    if kind != "malformed":
        with pytest.raises(ValidationError) as refusal:
            assign_case(
                actor=actor, case_id=case.pk, pathologist=recipient, seen=first.pk, reason=reason
            )
        assert refusal.value.message_dict == {"pathologist": [expected]}
    assert list(Assignment.objects.order_by("pk").values_list("pk", flat=True)) == chains
    assert AuditEvent.objects.filter(object_type="signout.assignment").count() == events


@pytest.mark.parametrize("actor_fixture", ["supervisor", "plain_assistant"])
@pytest.mark.parametrize("departure", ["lost_role", "deactivated"])
def test_a_pathologist_the_form_offered_is_named_after_leaving(
    request, client, actor_fixture, departure, make_user, pathologist, case
):
    """A16 kept: the page offered this pathologist (its signed claim says so); they left the role
    or were deactivated before the save. The refusal names them and keeps the reason. The service
    called without the claim, for an account never assigned, gives the generic refusal."""
    actor = request.getfixturevalue(actor_fixture)
    first = take_case(actor=pathologist, case_id=case.pk, seen=None)
    chosen = make_user(
        "offered-example", "pathologist", first_name="Quinn", last_name="Recipientexample"
    )
    client.force_login(actor)
    url = reverse("signout:assign", args=[case.pk])
    drawn = client.get(url).context["form"]
    assert str(chosen.pk) in {str(value) for value, _ in drawn.fields["pathologist"].choices}
    if departure == "lost_role":
        chosen.groups.remove(Group.objects.get(name="pathologist"))
        wording = f"{GENERIC} {NAME} does not hold it now."
    else:
        chosen.is_active = False
        chosen.save(update_fields=["is_active"])
        wording = f"{GENERIC} {NAME}'s account is inactive."
    response = client.post(
        url,
        {"seen": first.pk, "pathologist": chosen.pk, "reason": "Cover.", "offered": drawn.offered},
    )
    form = response.context["form"]
    assert list(form["pathologist"].errors) == [wording]
    assert form["reason"].value() == "Cover."
    with pytest.raises(ValidationError) as refusal:
        assign_case(
            actor=actor, case_id=case.pk, pathologist=chosen.pk, seen=first.pk, reason="Cover."
        )
    expected = GENERIC if departure == "lost_role" else wording  # still holds the role if inactive
    assert refusal.value.message_dict == {"pathologist": [expected]}
    assert list(Assignment.objects.filter(case=case)) == [first]


@pytest.mark.parametrize("claim", ["other_actor", "other_case", "tampered", "missing"])
def test_only_this_pages_own_claim_lets_a_refusal_name_someone(
    client, supervisor, make_user, pathologist, case, another_case, claim
):
    """The claim is signed for one actor and one case: another assigner's page, another case's
    page, an altered claim or none at all name nobody who left the role."""
    first = take_case(actor=pathologist, case_id=case.pk, seen=None)
    chosen = make_user(
        "claim-example", "pathologist", first_name="Quinn", last_name="Recipientexample"
    )
    other = make_user("claim-other-assigner", "supervisor")
    page_of = {"other_actor": (other, case), "other_case": (supervisor, another_case)}
    owner, on = page_of.get(claim, (supervisor, case))
    client.force_login(owner)
    offered = client.get(reverse("signout:assign", args=[on.pk])).context["form"].offered
    if claim == "tampered":
        offered = offered[:-2] + ("AA" if not offered.endswith("AA") else "BB")
    elif claim == "missing":
        offered = ""
    chosen.groups.remove(Group.objects.get(name="pathologist"))
    client.force_login(supervisor)
    response = client.post(
        reverse("signout:assign", args=[case.pk]),
        {"seen": first.pk, "pathologist": chosen.pk, "reason": "Cover.", "offered": offered},
    )
    assert list(response.context["form"]["pathologist"].errors) == [GENERIC]
    assert NAME not in response.content.decode()


def test_the_generic_refusal_is_the_same_for_every_unshown_id(
    client, supervisor, make_user, clinic, pathologist, case, another_case
):
    """The answers for the ids the pages do not show are identical, page and message alike."""
    first = take_case(actor=pathologist, case_id=case.pk, seen=None)
    client.force_login(supervisor)
    answers = set()
    for kind in [kind for kind, (named, _) in KINDS.items() if not named]:
        recipient = _recipient(kind, make_user, clinic, supervisor, another_case)
        response = client.post(
            reverse("signout:assign", args=[case.pk]),
            {"seen": first.pk, "pathologist": recipient, "reason": "Cover."},
        )
        answers.add(tuple(response.context["form"]["pathologist"].errors))
    assert answers == {(GENERIC,)}


# The reviewer's two A17 tests (fix-verification.md), with the rule above as their expectation.


@pytest.mark.parametrize("actor_fixture", ["supervisor", "plain_assistant"])
@pytest.mark.parametrize("kind", ["inactive", "other_staff", "portal", "missing"])
def test_assignment_recipient_refusal(
    request, client, actor_fixture, kind, make_user, clinic, case, pathologist
):
    actor = request.getfixturevalue(actor_fixture)
    first = take_case(actor=pathologist, case_id=case.pk, seen=None)
    name = "Synthetic Reviewer"
    if kind == "missing":
        recipient_id = 8700007
    else:
        roles = {"inactive": ["pathologist"], "other_staff": ["billing"], "portal": []}
        recipient = make_user(
            "recipient-example",
            *roles[kind],
            first_name="Synthetic",
            last_name="Reviewer",
            client=clinic if kind == "portal" else None,
        )
        recipient_id = recipient.pk
    client.force_login(actor)
    url = reverse("signout:assign", args=[case.pk])
    initial = client.get(url).context["form"]
    offered = {str(value) for value, label in initial.fields["pathologist"].choices}
    assert (str(recipient_id) in offered) == (kind == "inactive")
    if kind == "inactive":
        recipient.is_active = False
        recipient.save(update_fields=["is_active"])
    reason = "Covering the afternoon list."
    response = client.post(url, {"seen": first.pk, "pathologist": recipient_id, "reason": reason})
    assert response.status_code == 200
    form = response.context["form"]
    eligibility = "Choose an active account that holds the Pathologist role."
    # A17 (fix verification): only a pathologist the pages offered is named; every other id gets
    # the one generic refusal, on the form and from the service alike.
    expected = {
        "inactive": f"{eligibility} {name}'s account is inactive.",
        "other_staff": eligibility,
        "portal": eligibility,
        "missing": eligibility,
    }
    assert list(form["pathologist"].errors) == [expected[kind]]
    assert form["reason"].value() == reason
    assert b"recipient-example@example.invalid" not in response.content
    assert (name in response.content.decode()) == (kind == "inactive")
    with pytest.raises(ValidationError) as refusal:
        assign_case(
            actor=actor, case_id=case.pk, pathologist=recipient_id, seen=first.pk, reason=reason
        )
    assert refusal.value.message_dict == {"pathologist": [expected[kind]]}
    assert list(Assignment.objects.filter(case=case)) == [first]
    assert AuditEvent.objects.filter(object_type="signout.assignment").count() == 1


def test_refusal_text_omits_an_unrelated_inactive_staff_identity(make_user):
    """Check the message builder with a known fixture outside both documented pickers."""
    person = make_user(
        "archived-example", "billing", is_active=False, first_name="Archived", last_name="Example"
    )
    assert not pathologists().filter(pk=person.pk).exists()
    assert not worklist_pathologists().filter(pk=person.pk).exists()
    assert not Assignment.objects.filter(pathologist=person).exists()
    with pytest.raises(ValidationError) as refusal:
        _check_pathologist(person)
    assert refusal.value.message_dict["pathologist"] == [
        "Choose an active account that holds the Pathologist role."
    ]
