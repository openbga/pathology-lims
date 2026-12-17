"""The Screening queue guards its narrow projection, filters and role boundary."""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.roles import ROLES
from catalog.models import Priority
from core.models import AccessRecord, UserPreference
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import done

from .screen_helpers import block, details, direct, screen

pytestmark = pytest.mark.django_db
QUEUE = "cytology:screening"
FIGURE = "nongyn_to_screen"


@pytest.mark.parametrize("role", [*ROLES, ""])
def test_queue_access_obeys_effective_roles(client, make_user, role, cyto_case, screener):
    block(screener, cyto_case.parts.get(sequence=1))
    actor = make_user(f"queue-{role}", *((role,) if role else ()), is_superuser=not role)
    client.force_login(actor)
    for params in ({}, {"q": cyto_case.number}, {"ahead": "yes"}):
        response = client.get(reverse(QUEUE), params)
        assert "no-store" in response["Cache-Control"]
        if role in {"admin", "cytotechnologist"}:
            assert response.status_code == 200
        else:
            assert response.status_code == 403 and cyto_case.number.encode() not in response.content


def test_portal_and_anonymous_are_refused(client, make_user, clinic):
    queue = reverse(QUEUE)
    anonymous = client.get(queue)
    assert anonymous.status_code == 302 and reverse("account_login") in anonymous.url
    portal = make_user("screening-portal", "cytotechnologist", client=clinic)
    client.force_login(portal)
    assert client.get(queue).status_code == 403
    assert client.get(reverse("dashboard"), {"role": "cytotechnologist"}).url == reverse(
        "portal:home"
    )


def test_revoked_screener_cannot_reopen_the_list_or_saved_dashboard(
    client, make_user, cyto_case, screener
):
    block(screener, cyto_case.parts.get(sequence=1))
    reader = make_user("screening-revoked", "histotechnologist", "cytotechnologist")
    client.force_login(reader)
    dashboard = reverse("dashboard")
    queue = reverse(QUEUE)
    chosen = client.get(dashboard, {"role": "cytotechnologist"})
    assert chosen.context["figures"][0]["key"] == FIGURE
    assert UserPreference.objects.get(user=reader, key="dashboard.role").value == "cytotechnologist"
    assert client.get(dashboard).context["role"] == "cytotechnologist"
    assert client.get(queue).status_code == 200

    reader.groups.remove(Group.objects.get(name="cytotechnologist"))
    for params in ({}, {"role": "cytotechnologist"}):
        shown = client.get(dashboard, params)
        assert shown.context["role"] == "histotechnologist"
        assert FIGURE not in {row["key"] for row in shown.context["figures"]}
        assert queue.encode() not in shown.content
    assert client.get(queue).status_code == 403
    assert client.get(queue, {"ahead": "yes"}).status_code == 403


def test_screening_projects_only_queue_facts_and_searches_only_case_numbers(
    client,
    screener,
    accessioner,
    accession_args,
    nongyn,
    patient,
    he,
    histotechnologist,
):
    case = accession_case(
        actor=accessioner,
        **accession_args(
            case_type=nongyn,
            clinical_history="Synthetic private clinical history",
            clinical_diagnosis="Synthetic private clinical diagnosis",
            submitter_reference="ZY29-000719",
        ),
    )
    part = case.parts.get()
    details(screener, part, "Synthetic private adequacy")
    slide = direct(screener, part, he)
    done(histotechnologist, case, slide)
    screen(screener, case, notes="Synthetic private screening note")
    block(screener, part)  # the new block takes the case back to the queue
    client.force_login(screener)
    before = AccessRecord.objects.count()
    response = client.get(reverse(QUEUE))
    (row,) = response.context["page_obj"]
    assert row == {
        "pk": case.pk,
        "number": case.number,
        "received_at": case.received_at,
        "is_demonstration": False,
        "priority_name": "Routine",
    }
    assert f'href="{reverse("cytology:case", args=[case.pk])}"'.encode() in response.content
    for hidden in (
        patient.family_name,
        patient.given_names,
        patient.number,
        part.site_text,
        case.clinical_history,
        case.clinical_diagnosis,
        case.submitter_reference,
        "Synthetic private screening note",
        "Synthetic private adequacy",
        "Synthetic block.",
    ):
        assert hidden.encode() not in response.content
    match = client.get(reverse(QUEUE), {"q": f"  {case.number.lower()[:-1]}  "})
    assert match.context["page_obj"].object_list[0]["pk"] == case.pk
    for text in (patient.number, case.submitter_reference, part.site_text):
        empty = client.get(reverse(QUEUE), {"q": text})
        assert empty.context["page_obj"].paginator.count == 0
        assert b"No matching cases" in empty.content
    assert AccessRecord.objects.count() == before


def test_priority_filters_sorting_and_bad_parameters(
    client, screener, cyto_case, accessioner, accession_args, nongyn
):
    client.force_login(screener)
    queue = reverse(QUEUE)
    assert b"Nothing to screen" in client.get(queue).content
    urgent = Priority.objects.create(code="FIRST", name="First", position=1)
    other = accession_case(actor=accessioner, **accession_args(case_type=nongyn, priority=urgent))
    for case in (cyto_case, other):
        block(screener, case.parts.get(sequence=1))
    Priority.objects.filter(pk=urgent.pk).update(is_active=False)

    def listed(**params):
        response = client.get(queue, params)
        assert response.status_code == 200
        return [row["pk"] for row in response.context["page_obj"]]

    assert listed() == [other.pk, cyto_case.pk]
    assert listed(sort="-priority") == [cyto_case.pk, other.pk]
    assert listed(sort="number") == [cyto_case.pk, other.pk]
    assert listed(priority=urgent.pk, ahead="yes") == [other.pk]
    assert listed(priority=cyto_case.priority_id, ahead="yes") == []
    assert listed(sort="bad-value", page="bogus", per_page=50) == [other.pk, cyto_case.pk]
    for params in (
        {"ahead": "bad"},
        {"priority": "bad"},
        {"priority": 999999},
        {"q": "x" * 201},
        {"q": "N\x00-1"},
    ):
        failed = client.get(queue, params)
        assert failed.status_code == 200
        assert failed.context["page_obj"].paginator.count == 0
        assert b"These filters cannot be applied" in failed.content
    for size in ("bogus", "0", "26"):
        failed = client.get(queue, {"per_page": size})
        assert failed.status_code == 400
        assert b"Invalid page size" in failed.content
