"""Second-round checks for the scoped assignment corrections at 3287953."""

from urllib.parse import urljoin

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from accounts.roles import ROLES
from cases.status import with_status
from catalog.models import Stain
from core.models import AuditEvent
from histology.checking import handoffs, send_back
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide
from signout import views
from signout.models import Assignment
from signout.services import take_case
from signout.tests.helpers import page_cases
from signout.tests.test_review_round1_interface import document, elements
from signout.tests.test_review_round1_upgrade import command, demo_case, isolated_settings  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", ROLES)
def test_case_breadcrumb_opens_the_appropriate_list(client, case, make_user, role):
    reader = make_user("breadcrumb-example", role)
    client.force_login(reader)
    page = client.get(reverse("signout:case", args=[case.pk]))
    route = (
        "signout:worklist"
        if role in ("admin", "supervisor", "pathologist", "pathologists_assistant")
        else "cases:list"
    )
    assert page.context["crumbs"][0][1] == reverse(route)
    assert client.get(page.context["crumbs"][0][1]).status_code == 200


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "route,method",
    [("case", "get"), ("assign", "get"), ("assign", "post"), ("take", "get"), ("take", "post")],
)
def test_breadcrumb_uses_roles_from_the_page_reading(
    client, case, supervisor, pathologist, route, method, monkeypatch
):
    """Observe role reads made by the actual breadcrumb without changing the reader's roles."""
    client.force_login(pathologist if route == "take" else supervisor)
    observations = []
    original = views._crumbs

    def measured(*args):
        inside = connection.in_atomic_block
        with CaptureQueriesContext(connection) as queries:
            crumbs = original(*args)
        observations.append((inside, len(queries)))
        return crumbs

    monkeypatch.setattr(views, "_crumbs", measured)
    # An incomplete POST redraws the form.
    response = getattr(client, method)(reverse("signout:" + route, args=[case.pk]))
    assert response.status_code == 200 and len(observations) == 1
    inside, count = observations[0]
    assert inside or count == 0, (route, method, "queries outside the page reading", count)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("isolated_settings")
def test_reseeding_preserves_a_visitors_level_on_the_newly_assigned_demo_case():
    command("seed_demo")
    case = demo_case(3)
    actor = User.objects.get(username="demo_supervisor")
    send_back(
        actor=actor, case_id=case.pk, reason="Cut another level.", seen_handoffs=handoffs(case.pk)
    )
    block = Block.objects.get(part__case=case)
    last = Slide.objects.filter(block=block).order_by("-number").first()
    (slide,) = cut_slides(
        actor=actor,
        case_id=case.pk,
        cuts=[Cut(block.pk, last.number + 1, 1)],
        kind="level",
        stain=Stain.objects.get(is_default=True).pk,
    )
    assert slide.stained_at is None and slide.checked_at is None
    before = Slide.objects.filter(pk=slide.pk).values().get()
    assignments = list(Assignment.objects.order_by("pk").values())
    events = set(AuditEvent.objects.values_list("pk", flat=True))
    command("seed_demo")
    assert Slide.objects.filter(pk=slide.pk).values().get() == before
    assert list(Assignment.objects.order_by("pk").values()) == assignments
    assert set(AuditEvent.objects.values_list("pk", flat=True)) == events
    assert with_status(type(case).objects.all()).get(pk=case.pk).status == "in_histology"


@pytest.mark.parametrize(
    ("search", "clear"),
    [
        ("no-match", "Clear filters"),
        ("no-match", "Clear all"),
        ("match", "Clear all"),
        ("invalid", "Clear filters"),
    ],
)
def test_clearing_worklist_filters_returns_to_the_selected_person(
    client, supervisor, pathologist, case, search, clear
):
    take_case(actor=pathologist, case_id=case.pk, seen=None)
    client.force_login(supervisor)
    url = reverse("signout:worklist")
    query = {"pathologist": pathologist.pk, "q": case.number if search == "match" else "ZZZ"}
    if search == "invalid":
        # The pathologist is valid but the priority is not.
        query["priority"] = "8900000"
    response = client.get(url, query)
    button = next(a for a in elements(document(response), "a") if a.children == [clear])
    href = dict(button.attributes)["href"]
    destination = client.get(urljoin(url, href))
    assert page_cases(destination) == [case.pk], (clear, href, destination.context["whose"])


def test_assignment_accepts_a_bigint_account_offered_by_the_picker(
    client, supervisor, case, make_user
):
    person = make_user("large-id-example", "pathologist", pk=10**18)
    client.force_login(supervisor)
    url = reverse("signout:assign", args=[case.pk])
    form = client.get(url).context["form"]
    assert str(person.pk) in {str(pk) for pk, label in form.fields["pathologist"].choices}
    response = client.post(url, {"pathologist": person.pk, "seen": form["seen"].value()})
    assert (
        response.status_code,
        list(Assignment.objects.values_list("pathologist_id", flat=True)),
    ) == (302, [person.pk])


@pytest.mark.parametrize("route", ["assign", "take"])
def test_current_bigint_seen_is_preserved_on_input_error(
    client, case, supervisor, pathologist, pathologist_two, route
):
    row = Assignment.objects.create(
        pk=10**18, case=case, pathologist=pathologist, assigned_by=supervisor, sequence=1
    )
    client.force_login(supervisor if route == "assign" else pathologist_two)
    url = reverse("signout:" + route, args=[case.pk])
    form = client.get(url).context["form"]
    assert str(form["seen"].value()) == str(row.pk)
    data = {"seen": form["seen"].value(), "reason": ""}
    if route == "assign":
        data["pathologist"] = pathologist_two.pk
    response = client.post(url, data)
    assert response.status_code == 200
    redrawn = response.context["form"]
    assert redrawn["reason"].errors and str(redrawn["seen"].value()) == str(row.pk)
    assert not redrawn.non_field_errors(), list(redrawn.non_field_errors())


@pytest.mark.parametrize("route", ["assign", "take"])
def test_malformed_seen_is_reported_before_an_authorized_save(
    client, supervisor, pathologist, case, route
):
    client.force_login(supervisor if route == "assign" else pathologist)
    url = reverse("signout:" + route, args=[case.pk])
    data = {"seen": "0.0"}
    if route == "assign":
        data["pathologist"] = pathologist.pk
    response = client.post(url, data)
    assert (response.status_code, Assignment.objects.filter(case=case).count()) == (200, 0)
    assert "out of date" in " ".join(response.context["form"].non_field_errors())
