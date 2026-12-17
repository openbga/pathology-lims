"""The case and clinician figures of the supervisor's and accessioning's dashboards
(cases.dashboard, clients.dashboard), and the list filters they open: the case list's Open status,
Requisition files none and Ordering clinician none, and the clinician list's Urgent contact not
recorded. A figure and the list it opens count the same records. Synthetic data only."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.roles import ROLES
from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from attachments.services import withdraw_attachment
from cases import status
from cases.services import accession_case, attach_files
from catalog.models import Priority
from clients.models import Clinician

pytestmark = pytest.mark.django_db

STAFF_FIGURES = {
    "supervisor": ["work_by_stage", "sent_back"],
    "client_services": [
        "organizations_without_contact",
        "clinicians_without_urgent_contact",
        "cases_without_files",
        "cases_without_clinician",
    ],
}


@pytest.fixture
def urgent(db):
    return Priority.objects.create(code="URGENT", name="Urgent", position=1)


def accession(accessioner, accession_args, hours=1, **changes):
    received = timezone.now() - timedelta(hours=hours)
    return accession_case(
        actor=accessioner,
        **accession_args(
            received_at=received, collected_on=(received - timedelta(days=1)).date(), **changes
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


@pytest.mark.parametrize("role", ROLES)
def test_the_staff_figures_are_on_their_roles_pages_only(client, make_user, role):
    keys = list(figures(page(client, make_user(f"staff-{role}", role))))
    for owner, owned in STAFF_FIGURES.items():
        for key in owned:
            if key == "sent_back":
                assert (key in keys) == (role in ("supervisor", "histotechnologist")), role
            else:
                assert (key in keys) == (role == owner), (role, key)


def test_recently_added_organizations_is_on_the_accessioning_page_alone(client, make_user):
    for role in ROLES:
        response = page(client, make_user(f"recent-{role}", role))
        assert (response.context["recent_clients"] is not None) == (role == "client_services")


def test_work_in_progress_by_stage_counts_each_open_stage_as_its_list_does(
    client, make_user, accessioner, accession_args, urgent
):
    from histology.services import gross_part

    oldest = accession(accessioner, accession_args, hours=30, priority=urgent)
    accession(accessioner, accession_args, hours=5)
    grossed = accession(accessioner, accession_args, hours=3)
    from cases.models import Case

    gross_part(
        actor=make_user("pa-stage", "pathologists_assistant"),
        case_id=grossed.pk,
        part_id=Case.objects.get(pk=grossed.pk).parts.get().pk,
        description="Received in formalin.",
        submission="none",
        tissue_kept=False,
    )
    supervisor = make_user("stage-super", "supervisor")
    response = page(client, supervisor)
    figure = figures(response)["work_by_stage"]
    assert figure["kind"] == "stages"
    rows = {row["code"]: row for row in figure["rows"]}
    assert [row["code"] for row in figure["rows"]] == status.open_codes()
    assert rows["accessioned"]["count"] == 2 and rows["accessioned"]["ahead"] == 1
    assert rows["accessioned"]["oldest"] == Case.objects.get(pk=oldest.pk).received_at
    assert figure["count"] == 3
    for row in figure["rows"]:
        assert listed(client, row["url"]) == row["count"], row["code"]
        assert f'href="{row["url"]}"' in response.content.decode()
        # Each ahead count opens the same list with Priority order ahead of the default.
        assert listed(client, row["ahead_url"]) == row["ahead"], row["code"]
        assert f'href="{row["ahead_url"].replace("&", "&amp;")}"' in response.content.decode()
    assert listed(client, figure["url"]) == figure["count"]  # the Open choice


def test_open_leaves_out_closed_stages(client, make_user, accessioner, accession_args, monkeypatch):
    """A stage registered as closed (sign-out, a later item) is left out of Open and of the
    supervisor's table."""
    from django.db.models import Q

    accession(accessioner, accession_args)
    closed = status.Stage("closed_test", "Closed for the test", Q(pk__gt=0), closed=True)
    monkeypatch.setattr(status, "STAGES", [*status.STAGES, closed])
    client.force_login(make_user("open-super", "supervisor"))
    assert listed(client, reverse("cases:list") + "?status=open") == 0
    assert listed(client, reverse("cases:list") + "?status=closed_test") == 1
    figure = figures(page(client, make_user("open-super2", "supervisor")))["work_by_stage"]
    assert "closed_test" not in [row["code"] for row in figure["rows"]]
    assert figure["count"] == 0


def test_cases_without_a_requisition_file_or_ordering_clinician(
    client, make_user, accessioner, accession_args, clinician, urgent
):
    bare = accession(accessioner, accession_args, hours=20, priority=urgent)
    filed = accession(accessioner, accession_args, hours=10, ordering_clinician=clinician)
    attach_files(
        actor=accessioner,
        case_id=filed.pk,
        files=[inspect_bytes("requisition.txt", b"Synthetic requisition")],
    )
    withdrawn = accession(accessioner, accession_args, hours=5, ordering_clinician=clinician)
    attach_files(
        actor=accessioner,
        case_id=withdrawn.pk,
        files=[inspect_bytes("requisition.txt", b"Synthetic requisition two")],
    )
    withdraw_attachment(
        actor=make_user("withdrawing-super", "supervisor", grant=True),
        attachment_id=Attachment.objects.get(owner_id=str(withdrawn.pk)).pk,
        reason="Scanned the wrong requisition.",
    )
    response = page(client, accessioner)
    shown = figures(response)
    files, clinicians = shown["cases_without_files"], shown["cases_without_clinician"]
    # bare and withdrawn have no file that is not withdrawn; filed has one.
    assert (files["count"], files["ahead"]) == (2, 1)
    # only bare has no ordering clinician
    assert (clinicians["count"], clinicians["ahead"]) == (1, 1)
    from cases.models import Case

    assert files["oldest_at"] == Case.objects.get(pk=bare.pk).received_at
    for figure in (files, clinicians):
        assert listed(client, figure["url"]) == figure["count"]
        assert listed(client, figure["ahead_url"]) == figure["ahead"]
        assert f'href="{figure["ahead_url"].replace("&", "&amp;")}"' in response.content.decode()


def test_clinicians_without_an_urgent_findings_contact(client, make_user, accessioner, clinician):
    Clinician.objects.create(family_name="Examplenone", given_names="Ash")
    Clinician.objects.create(family_name="Examplephone", given_names="Bay", urgent_contact="phone")
    Clinician.objects.create(family_name="Exampleretired", given_names="Cy", is_active=False)
    response = page(client, accessioner)
    figure = figures(response)["clinicians_without_urgent_contact"]
    # the fixture's clinician and Examplenone; not the one with a contact, not the inactive one
    assert figure["count"] == 2
    assert listed(client, figure["url"]) == 2
    body = response.content.decode()
    assert "Examplenone" not in body and "Examplar" not in body  # no names on the dashboard


def test_the_new_list_filters_on_their_own(client, accessioner, accession_args, clinician):
    accession(accessioner, accession_args)
    accession(accessioner, accession_args, ordering_clinician=clinician)
    client.force_login(accessioner)
    url = reverse("cases:list")
    assert listed(client, url) == 2
    assert listed(client, url + "?clinician=none") == 1
    assert listed(client, url + "?files=none") == 2
    assert listed(client, url + "?status=open") == 2
    assert listed(client, url + "?files=bogus") == 0  # an invalid filter shows no rows
    assert listed(client, url + "?ahead=yes") == 0  # both are Routine, the default
    assert listed(client, url + "?ahead=bogus") == 0
    assert listed(client, reverse("clinicians:list") + "?urgent=none") == 1


@pytest.mark.parametrize("role", ["supervisor", "client_services"])
def test_a_page_runs_as_many_queries_for_one_case_as_for_forty(
    client, make_user, accessioner, accession_args, role
):
    reader = make_user(f"q-{role}", role)
    client.force_login(reader)

    def queries():
        client.get(reverse("dashboard"))
        with CaptureQueriesContext(connection) as captured:
            assert client.get(reverse("dashboard")).status_code == 200
        return len(captured.captured_queries)

    accession(accessioner, accession_args)
    one = queries()
    for hours in range(2, 41):
        accession(accessioner, accession_args, hours=hours)
    assert queries() == one
