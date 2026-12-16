"""The code system pages: who reads and who changes, the load form's refusals and success, stale
forms, and the lists' query budgets."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from codes.models import CodeSystem, Concept, ConceptLoad
from codes.services import CHANGED, create_code_system

from .conftest import KEEPERS, READ_ONLY, csv_file

pytestmark = pytest.mark.django_db


def read_routes(system):
    return [
        reverse("codes:system-list"),
        reverse("codes:system-detail", args=[system.pk]),
        reverse("codes:concept-list", args=[system.pk]),
    ]


def keeper_routes(system):
    return [
        reverse("codes:system-create"),
        reverse("codes:system-edit", args=[system.pk]),
        reverse("codes:concept-load", args=[system.pk]),
    ]


@pytest.mark.parametrize("role", KEEPERS + READ_ONLY)
def test_every_staff_role_reads_and_only_keepers_open_the_forms(client, make_user, role, loaded):
    client.force_login(make_user(f"u-{role}", role))
    for url in read_routes(loaded):
        assert client.get(url).status_code == 200, url
    page = client.get(reverse("codes:system-detail", args=[loaded.pk])).content.decode()
    keeper = role in KEEPERS
    assert (f'href="{reverse("codes:concept-load", args=[loaded.pk])}"' in page) is keeper
    assert (f'href="{reverse("codes:system-edit", args=[loaded.pk])}"' in page) is keeper
    for url in keeper_routes(loaded):
        assert client.get(url).status_code == (200 if keeper else 403), url
        if not keeper:
            assert client.post(url, {}).status_code == 403, url


def test_portal_accounts_and_visitors_are_refused(client, make_user, loaded):
    from clients.models import Client

    clinic = Client.objects.create(name="Example Clinic", account_number="EXCLIN")
    client.force_login(make_user("portal", client=clinic))
    for url in read_routes(loaded) + keeper_routes(loaded):
        assert client.get(url).status_code == 403, url
    client.logout()
    for url in read_routes(loaded):
        response = client.get(url)
        assert response.status_code == 302 and "/accounts/login/" in response["Location"]


def test_a_missing_code_system_is_not_found(client, keeper):
    client.force_login(keeper)
    for name in ("system-detail", "system-edit", "concept-load", "concept-list"):
        assert client.get(reverse(f"codes:{name}", args=[999])).status_code == 404


def test_create_then_load_then_read_the_concepts(client, keeper):
    client.force_login(keeper)
    response = client.post(
        reverse("codes:system-create"),
        {
            "name": "Invented codes",
            "address": "urn:oid:1.2.3.4",
            "licence_note": "The laboratory's own codes.",
        },
    )
    system = CodeSystem.objects.get(name="Invented codes")
    assert response["Location"] == reverse("codes:system-detail", args=[system.pk])
    response = client.post(
        reverse("codes:concept-load", args=[system.pk]),
        {
            "expected_revision": system.revision,
            "version": "2026-01",
            "reason": "First load",
            "file": csv_file("code,display\nA1,Invented one\nA2,Invented two\n", "codes.csv"),
        },
    )
    assert response.status_code == 302
    page = client.get(response["Location"]).content.decode()
    assert "Load 1 recorded: 2 added, 0 changed, 0 restored, 0 retired." in page
    assert "codes.csv" in page and "First load" in page and "2026-01" in page
    concepts = client.get(reverse("codes:concept-list", args=[system.pk])).content.decode()
    assert "A1" in concepts and "Invented two" in concepts


def test_a_faulty_file_is_refused_beside_the_field_and_nothing_is_loaded(client, keeper, loaded):
    client.force_login(keeper)
    response = client.post(
        reverse("codes:concept-load", args=[loaded.pk]),
        {
            "expected_revision": loaded.revision,
            "version": "v2",
            "file": csv_file("code,display\nB1,\nB1,x\n"),
        },
    )
    assert response.status_code == 200
    form = response.context["form"]
    assert "Line 2: no display text." in form.errors["file"]
    assert form["version"].value() == "v2"
    assert ConceptLoad.objects.filter(system=loaded).count() == 1


def test_a_stale_load_form_says_the_code_system_changed(client, keeper, loaded):
    client.force_login(keeper)
    response = client.post(
        reverse("codes:concept-load", args=[loaded.pk]),
        {"expected_revision": 1, "version": "v2", "file": csv_file("code,display\nZ,z\n")},
    )
    assert CHANGED in response.context["form"].non_field_errors()
    assert ConceptLoad.objects.filter(system=loaded).count() == 1


def test_a_retired_code_system_offers_no_load_and_refuses_one(client, keeper, loaded):
    client.force_login(keeper)
    client.post(
        reverse("codes:system-edit", args=[loaded.pk]),
        {
            "expected_revision": loaded.revision,
            "name": loaded.name,
            "address": loaded.address,
            "licence_note": loaded.licence_note,
            "reason": "Replaced",
        },
    )
    loaded.refresh_from_db()
    assert not loaded.is_active
    page = client.get(reverse("codes:system-detail", args=[loaded.pk])).content.decode()
    assert f'href="{reverse("codes:concept-load", args=[loaded.pk])}"' not in page
    assert "This code system is retired" in page
    response = client.post(
        reverse("codes:concept-load", args=[loaded.pk]),
        {
            "expected_revision": loaded.revision,
            "version": "v2",
            "file": csv_file("code,display\nZ,z\n"),
        },
    )
    assert "Make it active before loading concepts" in str(response.context["form"].errors)


def test_edit_needs_a_reason_and_a_stale_edit_keeps_the_typing(client, keeper, system):
    client.force_login(keeper)
    url = reverse("codes:system-edit", args=[system.pk])
    data = {
        "expected_revision": system.revision,
        "name": "Renamed codes",
        "address": system.address,
        "licence_note": system.licence_note,
        "is_active": "on",
    }
    response = client.post(url, data)
    assert "reason" in response.context["form"].errors
    stale = {**data, "expected_revision": 99, "reason": "Rename"}
    response = client.post(url, stale)
    assert CHANGED in response.context["form"].non_field_errors()
    assert response.context["form"]["name"].value() == "Renamed codes"
    response = client.post(url, {**data, "reason": "Rename"})
    assert response.status_code == 302
    system.refresh_from_db()
    assert system.name == "Renamed codes"
    history = client.get(reverse("codes:system-detail", args=[system.pk])).content.decode()
    assert "Code system changed" in history and "Rename" in history


def test_lists_search_filter_and_keep_a_query_budget(client, keeper, loaded):
    for number in range(30):
        create_code_system(
            actor=keeper,
            name=f"Extra codes {number}",
            address=f"urn:example:{number}",
            licence_note="Invented.",
        )
    client.force_login(keeper)
    with CaptureQueriesContext(connection) as list_queries:
        response = client.get(reverse("codes:system-list"))
    assert response.status_code == 200
    with CaptureQueriesContext(connection) as concept_queries:
        response = client.get(reverse("codes:concept-list", args=[loaded.pk]), {"q": "two"})
    page = response.content.decode()
    assert "X-2" in page and "X-1" not in page
    Concept.objects.filter(code="X-1").update(is_active=False)
    retired = client.get(reverse("codes:concept-list", args=[loaded.pk]), {"active": "no"})
    assert "X-1" in retired.content.decode() and "X-2" not in retired.content.decode()
    assert len(list_queries) < 30 and len(concept_queries) < 30


def test_an_invalid_filter_shows_no_rows(client, keeper, loaded):
    client.force_login(keeper)
    response = client.get(reverse("codes:concept-list", args=[loaded.pk]), {"active": "maybe"})
    assert "X-1" not in response.content.decode()


def test_concept_list_keeps_its_query_budget_beyond_one_page(client, keeper, system):
    from codes.services import load_concepts

    from .conftest import read

    text = "code,display\n" + "".join(f"P{i:03},Invented {i}\n" for i in range(60))
    load_concepts(
        actor=keeper, system_id=system.pk, expected_revision=1, version="1", read=read(text)
    )
    client.force_login(keeper)
    client.get(reverse("codes:concept-list", args=[system.pk]))
    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse("codes:concept-list", args=[system.pk]), {"per_page": 100})
    assert response.content.decode().count('<th scope="row"') == 60
    assert len(queries) < 30


def test_history_shows_the_version_only_when_a_load_changes_it(client, keeper, loaded):
    from codes.services import load_concepts

    from .conftest import read

    load_concepts(
        actor=keeper,
        system_id=loaded.pk,
        expected_revision=loaded.revision,
        version="v1",
        read=read("code,display\nX-1,Only one\n"),
    )
    client.force_login(keeper)
    history = client.get(reverse("codes:system-detail", args=[loaded.pk])).context["history"]
    assert history[-1]["title"] == "Concepts loaded (load 2)" and history[-1]["changes"] == []
    assert history[-2]["changes"] == [("Version loaded", "—", "v1")]
