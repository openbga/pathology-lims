"""The operator help describes the response as well as what is saved."""

import pytest
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.urls import reverse

from signout import views
from signout.models import Assignment
from signout.services import assign_case, take_case

pytestmark = pytest.mark.django_db


def test_initial_assign_refuses_a_reason_as_its_help_describes(
    client, supervisor, pathologist, case
):
    client.force_login(supervisor)
    response = client.post(
        reverse("signout:assign", args=[case.pk]),
        {"seen": 0, "pathologist": pathologist.pk, "reason": "Rotation change."},
    )
    assert (response.status_code, Assignment.objects.filter(case=case).count()) == (200, 0)


@pytest.mark.parametrize("departure", ["inactive", "role"])
def test_assign_refusal_names_a_previously_selected_recipient(
    client, supervisor, pathologist, pathologist_two, ready_case, departure
):
    first = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    client.force_login(supervisor)
    url = reverse("signout:assign", args=[ready_case.pk])
    page = client.get(url)
    field = page.context["form"].fields["pathologist"]
    assert field.queryset.filter(pk=pathologist_two.pk).exists()
    if departure == "role":
        pathologist_two.groups.remove(Group.objects.get(name="pathologist"))
    else:
        pathologist_two.is_active = False
        pathologist_two.save(update_fields=["is_active"])
    response = client.post(
        url,
        {
            "seen": first.pk,
            "pathologist": pathologist_two.pk,
            "reason": "Covering this queue.",
        },
    )
    assert response.status_code == 200 and Assignment.objects.count() == 1
    form = response.context["form"]
    assert form["reason"].value() == "Covering this queue."
    # A17 (coordinator's decision, 20:48): the service names the recipient only when it still
    # holds the role (an inactive holder) or had an assignment; one who lost the role without any
    # gets the generic refusal.
    # The refusal is on the recipient field, named or generic, and nowhere else (A25).
    generic = "Choose an active account that holds the Pathologist role."
    errors = list(form["pathologist"].errors)
    if departure == "inactive":
        assert errors == [f"{generic} {pathologist_two.username}'s account is inactive."]
    else:
        assert errors == [generic]
    assert set(form.errors) == {"pathologist"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["assign", "take"])
def test_stale_warning_and_form_name_the_same_current_holder(
    client, supervisor, pathologist, pathologist_two, make_user, ready_case, monkeypatch, action
):
    final_holder = make_user("review-final-holder", "pathologist")
    intended = make_user("review-proposed-holder", "pathologist")
    first = take_case(actor=pathologist, case_id=ready_case.pk, seen=None)
    client.force_login(supervisor if action == "assign" else intended)
    url = reverse("signout:" + action, args=[ready_case.pk])
    page = client.get(url)
    data = {"seen": page.context["form"]["seen"].value(), "reason": "Coverage."}
    if action == "assign":
        data["pathologist"] = intended.pk
    second = take_case(
        actor=pathologist_two, case_id=ready_case.pk, seen=first.pk, reason="Morning cover."
    )
    original = getattr(views, "_" + action)

    def next_shift_arrives_before_redraw(**kwargs):
        try:
            return original(**kwargs)
        except ValidationError:
            assign_case(
                actor=supervisor,
                case_id=ready_case.pk,
                pathologist=final_holder,
                seen=second.pk,
                reason="Afternoon cover.",
            )
            raise

    monkeypatch.setattr(views, "_" + action, next_shift_arrives_before_redraw)
    redrawn = client.post(url, data)
    assert redrawn.status_code == 200
    latest = Assignment.objects.get(case=ready_case, replaced_by__isnull=True)
    assert latest.pathologist_id == final_holder.pk and latest.sequence == 3
    form = redrawn.context["form"]
    assert str(form["seen"].value()) == str(latest.pk) and form["reason"].value() == "Coverage."
    note, warning = redrawn.context["note"], " ".join(form.non_field_errors())
    assert final_holder.username in note
    assert final_holder.username in warning, {"note": note, "warning": warning}
