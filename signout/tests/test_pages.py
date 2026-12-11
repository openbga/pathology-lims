"""The sign-out pages: who opens them, whose worklist is shown, the review page, the reveal
buttons, the assign and take forms with a stale or malformed claim, and no-store. Synthetic data
only."""

import pytest
from django.urls import reverse

from core.models import AccessKind, AccessRecord
from signout.models import Assignment
from signout.services import assign_case, take_case
from signout.tests.helpers import page_cases

pytestmark = pytest.mark.django_db

FAMILY_NAMES = ("Zzcasefamily", "Qqcasegiven")
STAFF = [
    "client_services",
    "histotechnologist",
    "billing",
    "pathologist",
    "pathologists_assistant",
    "supervisor",
    "admin",
]
LIST_READERS = ["supervisor", "pathologists_assistant", "pathologist", "admin"]
NOT_LIST_READERS = ["histotechnologist", "billing", "client_services"]


@pytest.fixture
def users(make_user):
    return {role: make_user(f"{role}-pg", role) for role in STAFF}


@pytest.fixture
def portal(make_user, clinic):
    return make_user("portal-pg", client=clinic)


@pytest.fixture
def assigned(supervisor, ready_case, pathologist):
    return assign_case(
        actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None
    )


def html(response):
    return response.content.decode()


def messages_of(response):
    return [str(message) for message in response.context["messages"]]


def reveal_url(patient):
    return reverse("patients:reveal", args=[patient.pk, "name"])


# --- Who sees the lists -------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["signout:worklist", "signout:unassigned"])
@pytest.mark.parametrize("role", LIST_READERS)
def test_list_readers_open_the_lists(client, users, name, role):
    client.force_login(users[role])
    assert client.get(reverse(name)).status_code == 200


@pytest.mark.parametrize("name", ["signout:worklist", "signout:unassigned"])
@pytest.mark.parametrize("role", NOT_LIST_READERS)
def test_other_staff_roles_are_refused_the_lists(client, users, name, role):
    client.force_login(users[role])
    assert client.get(reverse(name)).status_code == 403


@pytest.mark.parametrize("name", ["signout:worklist", "signout:unassigned"])
def test_anonymous_visitors_are_sent_to_sign_in(client, name):
    response = client.get(reverse(name))
    assert response.status_code == 302 and "login" in response["Location"]


@pytest.mark.parametrize("name", ["signout:worklist", "signout:unassigned"])
def test_a_portal_account_is_refused_the_lists(client, portal, name):
    client.force_login(portal)
    response = client.get(reverse(name))
    assert response.status_code in (302, 403, 404)
    assert "Zzcase" not in html(response)


def test_a_portal_account_is_refused_the_other_pages(client, portal, ready_case):
    client.force_login(portal)
    for name in ("case", "assign", "take", "take-now"):
        url = reverse(f"signout:{name}", args=[ready_case.pk])
        for response in (client.get(url), client.post(url, {"seen": "0"})):
            assert response.status_code in (302, 403, 404, 405), name
    assert not Assignment.objects.exists()


# --- Whose worklist -----------------------------------------------------------------------------


@pytest.fixture
def two_worklists(supervisor, pathologist, pathologist_two, ready_case, another_case):
    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
    assign_case(
        actor=supervisor, case_id=another_case.pk, pathologist=pathologist_two.pk, seen=None
    )


def test_a_pathologist_sees_only_their_own_cases(
    client, pathologist, pathologist_two, ready_case, another_case, two_worklists
):
    client.force_login(pathologist)
    response = client.get(reverse("signout:worklist"))
    assert page_cases(response) == [ready_case.pk]
    # Asking for a colleague's worklist changes nothing.
    response = client.get(reverse("signout:worklist") + f"?pathologist={pathologist_two.pk}")
    assert response.status_code == 200
    assert page_cases(response) == [ready_case.pk]
    assert another_case.number not in html(response)


def test_a_supervisor_chooses_whose_worklist(
    client, supervisor, pathologist, pathologist_two, ready_case, another_case, two_worklists
):
    client.force_login(supervisor)
    url = reverse("signout:worklist")
    assert page_cases(client.get(url + f"?pathologist={pathologist.pk}")) == [ready_case.pk]
    assert page_cases(client.get(url + f"?pathologist={pathologist_two.pk}")) == [another_case.pk]


def test_an_assistant_chooses_whose_worklist(
    client, users, pathologist_two, another_case, two_worklists
):
    client.force_login(users["pathologists_assistant"])
    response = client.get(reverse("signout:worklist") + f"?pathologist={pathologist_two.pk}")
    assert page_cases(response) == [another_case.pk]


def test_a_supervisor_without_a_choice_is_asked_to_choose(client, supervisor, two_worklists):
    client.force_login(supervisor)
    response = client.get(reverse("signout:worklist"))
    assert response.status_code == 200
    assert "Choose a pathologist" in html(response)


def test_a_supervisor_who_is_a_pathologist_sees_their_own_by_default(client, make_user, ready_case):
    both = make_user("super-patho", "supervisor", "pathologist")
    take_case(actor=both, case_id=ready_case.pk, seen=None)
    client.force_login(both)
    assert page_cases(client.get(reverse("signout:worklist"))) == [ready_case.pk]


def test_a_filter_narrows_the_worklist(client, supervisor, pathologist, two_worklists, ready_case):
    client.force_login(supervisor)
    url = reverse("signout:worklist") + f"?pathologist={pathologist.pk}"
    assert page_cases(client.get(url + "&group=histology")) == []
    assert page_cases(client.get(url + "&group=ready")) == [ready_case.pk]
    assert page_cases(client.get(url + f"&q={ready_case.number}")) == [ready_case.pk]
    assert page_cases(client.get(url + "&q=nomatch")) == []


def test_an_invalid_filter_shows_no_rows(client, supervisor, pathologist, two_worklists):
    client.force_login(supervisor)
    response = client.get(reverse("signout:worklist") + f"?pathologist={pathologist.pk}&group=zz")
    assert response.status_code == 200
    assert page_cases(response) == []


def test_the_unassigned_list_shows_cases_nobody_has(
    client, supervisor, ready_case, another_case, pathologist, assigned
):
    client.force_login(supervisor)
    assert page_cases(client.get(reverse("signout:unassigned"))) == [another_case.pk]


def test_the_unassigned_list_shows_a_case_whose_pathologist_left(
    client, supervisor, pathologist, ready_case, assigned
):
    pathologist.is_active = False
    pathologist.save()
    client.force_login(supervisor)
    response = client.get(reverse("signout:unassigned"))
    assert ready_case.pk in page_cases(response)


# --- The review page ----------------------------------------------------------------------------


@pytest.mark.parametrize("role", STAFF)
def test_every_staff_role_opens_the_review_page(client, users, ready_case, role):
    client.force_login(users[role])
    response = client.get(reverse("signout:case", args=[ready_case.pk]))
    assert response.status_code == 200 and ready_case.number in html(response)


def test_an_unknown_case_is_not_found(client, supervisor):
    client.force_login(supervisor)
    for name in ("case", "assign", "take"):
        assert client.get(reverse(f"signout:{name}", args=[987654])).status_code == 404


def test_opening_the_review_page_is_noted(client, supervisor, ready_case):
    client.force_login(supervisor)
    assert not AccessRecord.objects.filter(kind=AccessKind.RECORD).exists()
    client.get(reverse("signout:case", args=[ready_case.pk]))
    record = AccessRecord.objects.get(
        kind=AccessKind.RECORD, object_type="cases.case", object_id=str(ready_case.pk)
    )
    assert record.account_id == supervisor.pk


def test_the_review_page_offers_take_only_to_pathologists(client, users, ready_case):
    url = reverse("signout:case", args=[ready_case.pk])
    take_url = reverse("signout:take", args=[ready_case.pk])
    for role in STAFF:
        client.force_login(users[role])
        body = html(client.get(url))
        assert (f'action="{take_url}"' in body) is (role == "pathologist"), role


def test_the_review_page_offers_assign_only_to_assigners(client, users, ready_case):
    url = reverse("signout:case", args=[ready_case.pk])
    assign_url = reverse("signout:assign", args=[ready_case.pk])
    for role in STAFF:
        client.force_login(users[role])
        body = html(client.get(url))
        assert (f'href="{assign_url}"' in body) is (
            role in ("supervisor", "pathologists_assistant", "admin")
        ), role
        if role in ("supervisor", "admin"):
            assert ">Assign</a>" in body and ">Reassign</a>" not in body


def test_the_review_page_of_an_assigned_case(
    client, users, supervisor, pathologist, ready_case, assigned
):
    url = reverse("signout:case", args=[ready_case.pk])
    assign_url = reverse("signout:assign", args=[ready_case.pk])
    take_url = reverse("signout:take", args=[ready_case.pk])
    client.force_login(supervisor)
    body = html(client.get(url))
    assert ">Reassign</a>" in body and f'href="{assign_url}"' in body
    assert take_url not in body
    assert "Assignment history" in body
    client.force_login(users["pathologist"])  # another pathologist than the assignee
    body = html(client.get(url))
    assert ">Take over</a>" in body and f'href="{take_url}"' in body
    assert assign_url not in body and ">Reassign</a>" not in body
    client.force_login(pathologist)  # the assignee
    body = html(client.get(url))
    assert take_url not in body and "(you)" in body


# --- The patient's name -------------------------------------------------------------------------


def test_the_reveal_button_is_for_holders_of_the_capability(
    client, make_user, supervisor, patient, ready_case, another_case, viewer_pathologist
):
    plain_assistant = make_user("pa-plain", "pathologists_assistant")
    plain_pathologist = make_user("patho-plain", "pathologist")
    take_case(actor=viewer_pathologist, case_id=ready_case.pk, seen=None)
    unassigned = reverse("signout:unassigned")
    review = reverse("signout:case", args=[ready_case.pk])
    worklist = reverse("signout:worklist") + f"?pathologist={viewer_pathologist.pk}"
    shown = {
        supervisor: [unassigned, review, worklist],
        viewer_pathologist: [unassigned, review, worklist],
        plain_assistant: [unassigned, review, worklist],
        plain_pathologist: [unassigned, review],
    }
    for user, urls in shown.items():
        client.force_login(user)
        for url in urls:
            body = html(client.get(url))
            holds = user in (supervisor, viewer_pathologist)
            assert (reveal_url(patient) in body) is holds, (user.username, url)


def test_the_patients_name_is_never_in_a_page(
    client, users, supervisor, make_user, patient, ready_case, another_case, pathologist, assigned
):
    everyone = [*users.values(), supervisor, make_user("viewer-x", "pathologist", grant=True)]
    urls = [
        reverse("signout:worklist") + f"?pathologist={pathologist.pk}",
        reverse("signout:worklist"),
        reverse("signout:unassigned"),
        reverse("signout:case", args=[ready_case.pk]),
        reverse("signout:case", args=[another_case.pk]),
        reverse("signout:assign", args=[ready_case.pk]),
        reverse("signout:take", args=[ready_case.pk]),
        reverse("signout:take", args=[another_case.pk]),
    ]
    for user in everyone:
        client.force_login(user)
        for url in urls:
            response = client.get(url, follow=True)
            for name in FAMILY_NAMES:
                assert name not in html(response), (user.username, url)


# --- The assign form ----------------------------------------------------------------------------


def post_assign(client, case, **data):
    return client.post(reverse("signout:assign", args=[case.pk]), data)


def test_the_assign_form_assigns_and_goes_to_the_review_page(
    client, supervisor, pathologist, ready_case
):
    client.force_login(supervisor)
    page = client.get(reverse("signout:assign", args=[ready_case.pk]))
    assert page.status_code == 200
    assert page.context["form"]["seen"].value() == 0
    assert "reason" not in page.context["form"].fields
    response = post_assign(client, ready_case, seen="0", pathologist=pathologist.pk)
    assert response.status_code == 302
    assert response["Location"] == reverse("signout:case", args=[ready_case.pk])
    made = Assignment.objects.get()
    assert made.pathologist_id == pathologist.pk and made.assigned_by_id == supervisor.pk
    shown = client.get(response["Location"])
    assert "Assigned to patho" in " ".join(messages_of(shown))


def test_the_assign_form_reassigns_with_a_reason(
    client, supervisor, pathologist_two, ready_case, assigned
):
    client.force_login(supervisor)
    page = client.get(reverse("signout:assign", args=[ready_case.pk]))
    assert page.context["form"]["seen"].value() == assigned.pk
    assert "reason" in page.context["form"].fields
    response = post_assign(
        client, ready_case, seen=assigned.pk, pathologist=pathologist_two.pk, reason="Leave."
    )
    assert response.status_code == 302
    assert Assignment.objects.count() == 2
    assert "Reassigned" in " ".join(messages_of(client.get(response["Location"])))


def test_a_stale_page_saves_nothing_and_says_who_has_the_case(
    client, supervisor, pathologist, pathologist_two, ready_case
):
    client.force_login(supervisor)
    client.get(reverse("signout:assign", args=[ready_case.pk]))  # drawn when nobody had it
    taken = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    response = post_assign(
        client,
        ready_case,
        seen="0",
        pathologist=pathologist_two.pk,
        reason="Needs a dermatopathologist.",
    )
    assert response.status_code == 200
    assert Assignment.objects.count() == 1
    form = response.context["form"]
    errors = " ".join(form.non_field_errors())
    assert "changed after this page was drawn" in errors
    assert "patho took it" in errors
    assert form["reason"].value() == "Needs a dermatopathologist."
    assert str(form["pathologist"].value()) == str(pathologist_two.pk)
    assert form["seen"].value() == str(taken.pk)
    assert "Needs a dermatopathologist." in html(response)


def test_a_redrawn_form_then_saves_against_the_new_state(
    client, supervisor, pathologist, pathologist_two, ready_case
):
    client.force_login(supervisor)
    taken = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    stale = post_assign(
        client, ready_case, seen="0", pathologist=pathologist_two.pk, reason="Leave."
    )
    posted = {
        "seen": stale.context["form"]["seen"].value(),
        "pathologist": pathologist_two.pk,
        "reason": "Leave.",
    }
    assert posted["seen"] == str(taken.pk)
    assert post_assign(client, ready_case, **posted).status_code == 302
    assert Assignment.objects.count() == 2


def test_a_reassignment_without_a_reason_shows_a_field_error(
    client, supervisor, pathologist_two, ready_case, assigned
):
    client.force_login(supervisor)
    for reason in (None, "", "   "):
        data = {"seen": assigned.pk, "pathologist": pathologist_two.pk}
        if reason is not None:
            data["reason"] = reason
        response = post_assign(client, ready_case, **data)
        assert response.status_code == 200
        assert "reason" in response.context["form"].errors
    assert Assignment.objects.count() == 1


def test_the_same_pathologist_is_refused_with_the_typing_kept(
    client, supervisor, pathologist, ready_case, assigned
):
    client.force_login(supervisor)
    response = post_assign(
        client, ready_case, seen=assigned.pk, pathologist=pathologist.pk, reason="Again."
    )
    assert response.status_code == 200
    assert "already" in " ".join(response.context["form"].non_field_errors())
    assert response.context["form"]["reason"].value() == "Again."
    assert Assignment.objects.count() == 1


@pytest.mark.parametrize("seen", ["abc", "-1", "", "1.5", "99999999999999999999999", " "])
def test_a_malformed_claim_is_out_of_date_never_an_error(
    client, supervisor, pathologist, pathologist_two, ready_case, seen
):
    client.force_login(supervisor)
    response = post_assign(client, ready_case, seen=seen, pathologist=pathologist.pk)
    assert response.status_code == 200
    assert "out of date" in " ".join(response.context["form"].non_field_errors())
    assert response.context["form"]["seen"].value() == "0"
    assert not Assignment.objects.exists()
    first = assign_case(
        actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None
    )
    response = post_assign(
        client, ready_case, seen=seen, pathologist=pathologist_two.pk, reason="Leave."
    )
    assert response.status_code == 200
    assert "out of date" in " ".join(response.context["form"].non_field_errors())
    assert response.context["form"]["seen"].value() == str(first.pk)
    assert Assignment.objects.count() == 1


def test_an_unknown_pathologist_is_a_field_error(client, supervisor, ready_case):
    client.force_login(supervisor)
    for value in ("999999", "abc", ""):
        response = post_assign(client, ready_case, seen="0", pathologist=value)
        assert response.status_code == 200
        assert "pathologist" in response.context["form"].errors
    assert not Assignment.objects.exists()


def test_the_assign_form_offers_only_pathologists(
    client, supervisor, pathologist, pathologist_two, make_user, ready_case
):
    make_user("admin-pg2", "admin")
    make_user("patho-off-pg", "pathologist", is_active=False)
    client.force_login(supervisor)
    page = client.get(reverse("signout:assign", args=[ready_case.pk]))
    offered = set(page.context["form"].fields["pathologist"].queryset.values_list("pk", flat=True))
    assert offered == {pathologist.pk, pathologist_two.pk}


@pytest.mark.parametrize("role", ["pathologist", "histotechnologist", "billing", "client_services"])
def test_only_assigners_open_and_post_the_assign_form(client, users, pathologist, ready_case, role):
    client.force_login(users[role])
    assert client.get(reverse("signout:assign", args=[ready_case.pk])).status_code == 403
    response = post_assign(client, ready_case, seen="0", pathologist=pathologist.pk)
    assert response.status_code == 403
    assert not Assignment.objects.exists()


def test_the_assign_form_refuses_get_only_methods_other_than_get_and_post(
    client, supervisor, ready_case
):
    client.force_login(supervisor)
    assert client.put(reverse("signout:assign", args=[ready_case.pk])).status_code == 405


# --- The take pages -----------------------------------------------------------------------------


def post_take(client, case, **data):
    return client.post(reverse("signout:take", args=[case.pk]), data)


def test_a_pathologist_takes_a_case_from_its_page(client, pathologist, ready_case):
    client.force_login(pathologist)
    page = client.get(reverse("signout:take", args=[ready_case.pk]))
    assert page.status_code == 200 and "Take this case" in html(page)
    response = post_take(client, ready_case, seen="0")
    assert response.status_code == 302
    assert response["Location"] == reverse("signout:case", args=[ready_case.pk])
    made = Assignment.objects.get()
    assert made.taken and made.pathologist_id == pathologist.pk
    assert "You took this case" in " ".join(messages_of(client.get(response["Location"])))


def test_taking_over_needs_a_reason(client, pathologist, pathologist_two, ready_case):
    colleague = take_case(actor=pathologist_two, case_id=ready_case.pk, seen=None)
    client.force_login(pathologist)
    page = client.get(reverse("signout:take", args=[ready_case.pk]))
    assert "Take over" in html(page) and page.context["form"]["seen"].value() == colleague.pk
    response = post_take(client, ready_case, seen=colleague.pk)
    assert response.status_code == 200 and "reason" in response.context["form"].errors
    assert Assignment.objects.count() == 1
    response = post_take(client, ready_case, seen=colleague.pk, reason="Covering leave.")
    assert response.status_code == 302 and Assignment.objects.count() == 2
    assert "took over" in " ".join(messages_of(client.get(response["Location"])))


def test_the_take_page_of_ones_own_case_goes_back_to_the_review_page(
    client, pathologist, ready_case, assigned
):
    client.force_login(pathologist)
    response = client.get(reverse("signout:take", args=[ready_case.pk]), follow=True)
    assert response.redirect_chain[-1][0] == reverse("signout:case", args=[ready_case.pk])
    assert "assigned to you already" in " ".join(messages_of(response))


def test_a_stale_take_keeps_the_typing(
    client, pathologist, pathologist_two, supervisor, ready_case
):
    client.force_login(pathologist)
    client.get(reverse("signout:take", args=[ready_case.pk]))
    other = take_case(actor=pathologist_two, case_id=ready_case.pk, seen=None)
    response = post_take(client, ready_case, seen="0", reason="I will cover it.")
    assert response.status_code == 200
    form = response.context["form"]
    assert "changed after this page was drawn" in " ".join(form.non_field_errors())
    assert form["reason"].value() == "I will cover it." and form["seen"].value() == str(other.pk)
    assert Assignment.objects.count() == 1


@pytest.mark.parametrize("role", ["supervisor", "pathologists_assistant", "admin", "billing"])
def test_only_pathologists_take(client, users, ready_case, role):
    client.force_login(users[role])
    assert client.get(reverse("signout:take", args=[ready_case.pk])).status_code == 403
    assert post_take(client, ready_case, seen="0").status_code == 403
    assert not Assignment.objects.exists()


def test_take_now_takes_an_unassigned_case(client, pathologist, ready_case):
    client.force_login(pathologist)
    response = client.post(reverse("signout:take-now", args=[ready_case.pk]), {"seen": "0"})
    assert response.status_code == 302 and response["Location"] == reverse("signout:unassigned")
    assert Assignment.objects.get().pathologist_id == pathologist.pk
    shown = client.get(response["Location"])
    assert "You took this case" in " ".join(messages_of(shown))
    assert ready_case.pk not in page_cases(shown)


def test_take_now_on_a_case_taken_meanwhile_writes_nothing(
    client, pathologist, pathologist_two, ready_case
):
    client.force_login(pathologist)
    take_case(actor=pathologist_two, case_id=ready_case.pk, seen=None)
    response = client.post(
        reverse("signout:take-now", args=[ready_case.pk]), {"seen": "0"}, follow=True
    )
    assert response.status_code == 200
    assert any("changed after this page was drawn" in text for text in messages_of(response))
    assert Assignment.objects.count() == 1


@pytest.mark.parametrize("seen", ["1", "abc", "", "-1"])
def test_take_now_refuses_a_claim_other_than_none(client, pathologist, ready_case, seen):
    client.force_login(pathologist)
    response = client.post(reverse("signout:take-now", args=[ready_case.pk]), {"seen": seen})
    assert response.status_code == 302
    assert response["Location"] == reverse("signout:case", args=[ready_case.pk])
    assert not Assignment.objects.exists()


def test_take_now_is_for_pathologists_and_posts_only(client, supervisor, pathologist, ready_case):
    url = reverse("signout:take-now", args=[ready_case.pk])
    client.force_login(supervisor)
    assert client.post(url, {"seen": "0"}).status_code == 403
    client.force_login(pathologist)
    assert client.get(url).status_code == 405
    assert not Assignment.objects.exists()


def test_the_unassigned_list_offers_take_to_pathologists_only(
    client, supervisor, pathologist, ready_case
):
    take = reverse("signout:take-now", args=[ready_case.pk])
    client.force_login(supervisor)
    assert take not in html(client.get(reverse("signout:unassigned")))
    client.force_login(pathologist)
    assert take in html(client.get(reverse("signout:unassigned")))


# --- No store -----------------------------------------------------------------------------------


def test_signed_in_answers_are_not_stored(client, supervisor, pathologist, ready_case, assigned):
    client.force_login(supervisor)
    urls = [
        reverse("signout:worklist"),
        reverse("signout:worklist") + f"?pathologist={pathologist.pk}",
        reverse("signout:unassigned"),
        reverse("signout:case", args=[ready_case.pk]),
        reverse("signout:assign", args=[ready_case.pk]),
        reverse("signout:case", args=[987654]),
        reverse("signout:take", args=[ready_case.pk]),  # 403 for a supervisor
    ]
    for url in urls:
        assert "no-store" in client.get(url)["Cache-Control"], url
    response = post_assign(client, ready_case, seen="abc", pathologist=pathologist.pk)
    assert "no-store" in response["Cache-Control"]
