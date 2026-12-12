"""The Pathologist's dashboard figures (signout.dashboard): My cases ready for review, My cases in
histology and Unassigned cases ready for review. Each counts the rows of the list it opens, and
its ahead count opens that list with Priority order; "my" is the signed-in pathologist alone; the
unassigned figure is on the Pathologist's, the Pathologists' assistant's and the supervisor's
pages; a page runs as many queries for 1 case as for 40. Synthetic data only."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ROLES
from catalog.models import Priority
from histology.tests.helpers import accession_case
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - accession and assignment fixtures
from signout.tests.conftest import gross_all

pytestmark = pytest.mark.django_db

MINE = ("my_ready_for_review", "my_in_histology")
WAITING = "my_waiting_for_further_work"
UNASSIGNED = "unassigned_ready_for_review"
UNASSIGNED_PAGES = ("pathologist", "pathologists_assistant", "supervisor")


@pytest.fixture
def urgent(db):
    return Priority.objects.create(code="URGENT", name="Urgent", position=1)


def new_case(accessioner, accession_args, punch, formalin, *, hours, **changes):
    received = timezone.now() - timedelta(hours=hours)
    return accession_case(
        actor=accessioner,
        **accession_args(
            received_at=received,
            collected_on=(received - timedelta(days=1)).date(),
            parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}],
            **changes,
        ),
    )


def page(client, user, **params):
    client.force_login(user)
    response = client.get(reverse("dashboard"), params)
    assert response.status_code == 200
    return response


def figures(response):
    return {figure["key"]: figure for figure in response.context["figures"]}


def listed(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return response.context["page_obj"].paginator.count


@pytest.fixture
def review(
    accessioner,
    accession_args,
    punch,
    formalin,
    assistant,
    supervisor,
    pathologist,
    pathologist_two,
    urgent,
):
    """Cases ready for review and still in histology, some the pathologist's, some a
    colleague's, some nobody's, some urgent."""
    made = {}

    def make(name, hours, ready, whose=None, **changes):
        case = new_case(accessioner, accession_args, punch, formalin, hours=hours, **changes)
        if ready:
            gross_all(assistant, case)
        if whose is not None:
            assign_case(actor=supervisor, case_id=case.pk, pathologist=whose.pk, seen=None)
        made[name] = case

    make("mine_ready_urgent", 30, True, pathologist, priority=urgent)
    make("mine_ready", 5, True, pathologist)
    make("mine_histology", 40, False, pathologist)
    make("colleague_ready", 3, True, pathologist_two)
    make("nobody_ready_urgent", 50, True, priority=urgent)
    make("nobody_ready", 2, True)
    make("nobody_histology", 1, False)
    return made


@pytest.mark.parametrize("role", ROLES)
def test_the_figures_are_on_their_roles_pages_only(client, make_user, role):
    keys = figures(page(client, make_user(f"pd-{role}", role)))
    for key in (*MINE, WAITING):
        assert (key in keys) == (role == "pathologist"), (role, key)
    assert (UNASSIGNED in keys) == (role in UNASSIGNED_PAGES), role


def test_my_figures_count_my_cases_only_and_open_my_worklist(client, pathologist, review):
    response = page(client, pathologist)
    shown = figures(response)
    ready, histology = shown["my_ready_for_review"], shown["my_in_histology"]
    assert (ready["count"], ready["ahead"]) == (2, 1)
    assert (histology["count"], histology["ahead"]) == (1, 0)
    assert ready["oldest_at"] == review["mine_ready_urgent"].received_at
    assert histology["oldest_at"] == review["mine_histology"].received_at
    body = response.content.decode()
    for figure in (ready, histology):
        assert f'href="{figure["url"].replace("&", "&amp;")}"' in body
        assert listed(client, figure["url"]) == figure["count"]
        assert listed(client, figure["ahead_url"]) == figure["ahead"]


def test_a_colleagues_page_counts_their_own(client, pathologist_two, review):
    shown = figures(page(client, pathologist_two))
    assert shown["my_ready_for_review"]["count"] == 1  # colleague_ready
    assert shown["my_in_histology"]["count"] == 0


@pytest.mark.parametrize("role", UNASSIGNED_PAGES)
def test_unassigned_ready_counts_its_list_on_every_page_that_has_it(
    client, make_user, pathologist, review, role
):
    reader = pathologist if role == "pathologist" else make_user(f"un-{role}", role)
    figure = figures(page(client, reader))[UNASSIGNED]
    assert (figure["count"], figure["ahead"]) == (2, 1)
    assert figure["oldest_at"] == review["nobody_ready_urgent"].received_at
    assert listed(client, figure["url"]) == figure["count"]
    assert listed(client, figure["ahead_url"]) == figure["ahead"]


def test_a_case_whose_pathologist_can_no_longer_take_cases_is_unassigned(
    client, pathologist, pathologist_two, supervisor, review
):
    pathologist_two.is_active = False
    pathologist_two.save(update_fields=["is_active"])
    figure = figures(page(client, supervisor))[UNASSIGNED]
    assert figure["count"] == 3  # colleague_ready joins the two nobody has
    assert listed(client, figure["url"]) == 3


def test_the_page_never_names_the_patient(client, pathologist, review):
    body = page(client, pathologist).content.decode()
    for name in ("Zzcasefamily", "Qqcasegiven"):
        assert name not in body
    assert review["mine_ready"].patient.number not in body


def test_the_pathologist_page_opens_first_for_a_pathologist_who_also_assists(
    client, pathologist, make_user
):
    from django.contrib.auth.models import Group

    pathologist.groups.add(Group.objects.get_or_create(name="pathologists_assistant")[0])
    assert page(client, pathologist).context["role"] == "pathologist"


@pytest.mark.parametrize("role", ["pathologist", "supervisor"])
def test_a_page_runs_as_many_queries_for_one_case_as_for_forty(
    client,
    make_user,
    pathologist,
    accessioner,
    accession_args,
    punch,
    formalin,
    assistant,
    supervisor,
    role,
):
    reader = pathologist if role == "pathologist" else supervisor
    client.force_login(reader)

    def queries():
        client.get(reverse("dashboard"))
        with CaptureQueriesContext(connection) as captured:
            assert client.get(reverse("dashboard")).status_code == 200
        return len(captured.captured_queries)

    def make(hours):
        case = new_case(accessioner, accession_args, punch, formalin, hours=hours)
        if hours % 2:
            gross_all(assistant, case)
        if hours % 3:
            assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist.pk, seen=None)

    make(1)
    one = queries()
    for hours in range(2, 41):
        make(hours)
    assert queries() == one


def test_an_administrator_who_is_not_a_pathologist_has_no_cases_of_their_own(
    client, make_user, review
):
    """PD1's neighbour: the admin role also does a pathologist's work, but holds no worklist of
    its own; its My figures are zero and open its (empty) worklist."""
    admin = make_user("pd-admin-only", "admin")
    shown = figures(page(client, admin, role="pathologist"))
    for key in MINE:
        assert shown[key]["count"] == 0 and shown[key]["ahead"] == 0
        assert listed(client, shown[key]["url"]) == 0
    assert WAITING not in shown
    assert shown[UNASSIGNED]["count"] == 2  # nobody's two ready cases
