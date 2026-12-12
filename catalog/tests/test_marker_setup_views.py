"""Staff-facing marker setup, using signed evidence from the actual reference data forms."""

import pytest
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog import services
from catalog.models import MarkerChoice, MarkerPanel, Stain
from catalog.selectors import current_marker_panel, current_revision, offered_marker_panels

from .conftest import KEEPERS, READ_ONLY

pytestmark = pytest.mark.django_db


@pytest.fixture
def marker_revisions(keeper):
    return tuple(
        current_revision(services.create_stain(actor=keeper, code=code, name=name, kind=kind))
        for code, name, kind in (
            ("DEMO-IHC", "Example antibody marker", "ihc"),
            ("DEMO-ISH", "Example probe marker", "ish"),
        )
    )


@pytest.fixture
def marker_setup(keeper, marker_revisions):
    choice = services.create_marker_choice(
        actor=keeper, code="DEMO-RESULT", name="Example result wording", position=12
    )
    panel = services.create_marker_panel(
        actor=keeper,
        code="DEMO-PANEL",
        name="Example marker panel",
        member_revision_ids=[row.pk for row in marker_revisions],
    )
    return choice, panel


def url(kind, page, obj=None):
    return reverse(f"catalog:{kind}-{page}", args=[obj.pk] if obj is not None else [])


def position_field(revision):
    return f"marker_position_{revision.pk}"


def evidence(page):
    return page.context["form"]["marker_evidence"].value()


@pytest.mark.parametrize(
    "kind, noun", [("marker-choice", "marker result choices"), ("marker-panel", "marker panels")]
)
def test_laboratory_marker_lists_start_empty(client, keeper, kind, noun):
    client.force_login(keeper)
    page = client.get(url(kind, "list"))
    assert f"No {noun} yet".encode() in page.content
    assert not page.context["page_obj"].object_list


@pytest.mark.parametrize("kind", ["marker-choice", "marker-panel"])
def test_marker_reference_list_query_budget_is_independent_of_page_size(
    client, keeper, marker_revisions, kind
):
    client.force_login(keeper)
    for number in range(105):
        details = {
            "actor": keeper,
            "code": f"BUDGET{number}",
            "name": f"Example reference entry {number:03d}",
        }
        if kind == "marker-panel":
            services.create_marker_panel(
                **details, member_revision_ids=[revision.pk for revision in marker_revisions]
            )
        else:
            services.create_marker_choice(**details)
    path = url(kind, "list")
    with CaptureQueriesContext(connection) as few:
        small = client.get(path, {"per_page": "25"})
    with CaptureQueriesContext(connection) as many:
        large = client.get(path, {"per_page": "100"})
    assert small.status_code == large.status_code == 200
    assert len(small.context["page_obj"]) == 25
    assert len(large.context["page_obj"]) == 100
    assert len(many) <= len(few) + 1, (len(few), len(many))
    assert len(many) <= 25


@pytest.mark.parametrize("role", KEEPERS + READ_ONLY)
def test_staff_read_both_catalogs_and_only_keepers_open_forms(
    client, make_user, marker_setup, role
):
    client.force_login(make_user(f"demo-{role}", role))
    for kind, record in zip(("marker-choice", "marker-panel"), marker_setup, strict=True):
        for page in ("list", "detail", "history"):
            response = client.get(url(kind, page, None if page == "list" else record))
            assert response.status_code == 200
            assert record.name.encode() in response.content
            assert b"Reference data" in response.content
        expected = 200 if role in KEEPERS else 403
        assert client.get(url(kind, "create")).status_code == expected
        assert client.get(url(kind, "edit", record)).status_code == expected


def test_portal_account_cannot_read_or_mutate_marker_setup(client, portal_user, marker_setup):
    client.force_login(portal_user)
    for kind, record in zip(("marker-choice", "marker-panel"), marker_setup, strict=True):
        for page in ("list", "create", "detail", "history", "edit"):
            args = record if page in ("detail", "history", "edit") else None
            path = url(kind, page, args)
            assert client.get(path).status_code == 403
            if page in ("create", "edit"):
                assert client.post(path).status_code == 403


def test_choices_create_retire_restore_and_preserve_historical_wording(client, keeper):
    client.force_login(keeper)
    add = url("marker-choice", "create")
    data = {"name": "Example wording", "code": " example ", "position": "16"}
    response = client.post(add, data)
    assert response.status_code == 302
    choice = MarkerChoice.objects.get(code="EXAMPLE")
    assert choice.position == 16
    duplicate = client.post(add, {**data, "name": "eXAMPLE WORDING", "code": "other"})
    assert duplicate.context["form"].errors["name"] == [
        "Another active marker result already has this name."
    ]
    duplicate_code = client.post(add, {**data, "name": "Another result"})
    assert duplicate_code.context["form"].errors["code"] == [
        "Another marker result already uses this code."
    ]

    change = url("marker-choice", "edit", choice)
    revised = {
        "name": "Updated example wording",
        "position": "4",
        "expected_revision": choice.revision,
        "is_active": "on",
        "code": "FORGED",
    }
    missing = client.post(change, revised)
    assert "reason" in missing.context["form"].errors
    assert client.post(change, {**revised, "reason": "Wording updated"}).status_code == 302
    stale = client.post(change, {**revised, "reason": "Late revision"})
    assert "This marker result changed." in stale.context["form"].errors["__all__"][0]
    assert stale.context["form"]["name"].value() == revised["name"]
    choice.refresh_from_db()
    assert choice.code == "EXAMPLE"
    retire = {**revised, "expected_revision": choice.revision, "is_active": "", "reason": "Retired"}
    assert client.post(change, retire).status_code == 302
    assert (
        client.post(add, {**data, "code": "OTHER", "name": "updated EXAMPLE wording"}).status_code
        == 302
    )
    restore = {**retire, "expected_revision": choice.revision + 1, "is_active": "on"}
    assert "name" in client.post(change, restore).context["form"].errors
    restored = {**restore, "name": "Restored wording", "reason": "Back in use"}
    assert client.post(change, restored).status_code == 302

    page = client.get(url("marker-choice", "history", choice))
    for text in (
        b"Revision 1",
        b"Revision 4",
        b"Example wording",
        b"Updated example wording",
        b"Wording updated",
        b"Retired",
        b"Back in use",
        b"Order 16",
        b"Order 4",
    ):
        assert text in page.content
    assert list(choice.revisions.order_by("sequence").values_list("is_active", flat=True)) == [
        True,
        True,
        False,
        True,
    ]


def test_panel_creation_order_uniqueness_and_input_retention(client, keeper, marker_revisions):
    client.force_login(keeper)
    one, two = marker_revisions
    path = url("marker-panel", "create")
    page = client.get(path)
    data = {
        "name": "Example panel",
        "code": " example ",
        "marker_evidence": evidence(page),
        position_field(one): "9",
        position_field(two): "9",
    }
    conflict = client.post(path, data)
    assert conflict.context["form"].errors[position_field(two)] == ["Use each position only once."]
    assert conflict.context["form"]["name"].value() == data["name"]
    assert conflict.context["form"][position_field(two)].value() == "9"
    data[position_field(two)] = "1"
    response = client.post(path, data)
    assert response.status_code == 302
    panel = MarkerPanel.objects.get(code="EXAMPLE")
    revision = current_marker_panel(panel)
    assert list(revision.members.values_list("position", "stain_revision_id")) == [
        (1, two.pk),
        (2, one.pk),
    ]
    duplicate = client.post(path, {**data, "code": "OTHER", "name": "eXAMPLE PANEL"})
    assert duplicate.context["form"].errors["name"] == [
        "Another active marker panel already has this name."
    ]

    response = client.get(url("marker-panel", "detail", panel))
    assert b"Example probe marker (DEMO-ISH), revision 1" in response.content
    assert b"Immunohistochemistry" in response.content
    assert b"In situ hybridization" in response.content
    assert [row.stain_revision.pk for row, _ in response.context["panel_members"]] == [
        two.pk,
        one.pk,
    ]


@pytest.mark.parametrize(
    "mode", ["missing", "altered", "wrong-record", "unknown-marker", "forged-version"]
)
def test_panel_rejects_unsigned_or_mismatched_evidence(
    client, keeper, marker_setup, marker_revisions, mode
):
    client.force_login(keeper)
    _, panel = marker_setup
    edit = url("marker-panel", "edit", panel)
    checked = evidence(client.get(edit))
    option = position_field(marker_revisions[0])
    data = {
        "name": "Example panel modification",
        "is_active": "on",
        "reason": "Update roster",
        "expected_revision": panel.revision,
        "marker_evidence": checked,
        option: "1",
    }
    if mode == "missing":
        del data["marker_evidence"]
    elif mode == "altered":
        data["marker_evidence"] += "x"
    elif mode == "wrong-record":
        data["marker_evidence"] = evidence(client.get(url("marker-panel", "create")))
    elif mode == "unknown-marker":
        data["marker_position_0"] = "2"
    else:
        data["expected_revision"] = panel.revision + 1
    response = client.post(edit, data)
    assert response.status_code == 200
    assert "marker_evidence" in response.context["form"].errors
    assert panel.revisions.count() == 1


def test_same_revision_retirement_race_cannot_replace_reviewed_counts(
    client, keeper, marker_setup, marker_revisions
):
    client.force_login(keeper)
    _, panel = marker_setup
    first, second = marker_revisions
    edit = url("marker-panel", "edit", panel)
    verified = evidence(client.get(edit))
    stain = services.update_stain(
        actor=keeper,
        stain_id=first.stain_id,
        expected_revision=1,
        reason="Taken out of use",
        is_active=False,
    )
    retired = client.get(url("marker-panel", "detail", panel))
    assert b"Retired. Remove or replace this marker." in retired.content
    services.update_stain(
        actor=keeper,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="Returned to use",
        is_active=True,
    )
    assert current_revision(stain).pk == first.pk
    assert not offered_marker_panels().filter(panel=panel).exists()
    assert b"Needs review" in client.get(url("marker-panel", "list")).content
    response = client.get(url("marker-panel", "detail", panel))
    assert b"Active again. Review this marker before using the panel." in response.content

    data = {
        "name": "Example restored panel",
        "expected_revision": panel.revision,
        "marker_evidence": verified,
        "is_active": "on",
        "reason": "Reviewed the restored marker",
        position_field(first): "2",
        position_field(second): "1",
    }
    refused = client.post(edit, data)
    assert b"The marker list changed. Reload and review the panel." in refused.content
    assert evidence(refused) == verified
    assert refused.context["form"][position_field(first)].value() == "2"
    assert panel.revisions.count() == 1

    fresh = client.get(edit)
    assert fresh.context["form"][position_field(first)].value() is None
    assert fresh.context["form"][position_field(second)].value() == 2
    assert evidence(fresh) != verified
    reviewed = {**data, "marker_evidence": evidence(fresh)}
    missing_review = client.post(edit, reviewed)
    assert missing_review.context["form"].errors["review_order"] == [
        "Confirm the revised marker order."
    ]
    assert panel.revisions.count() == 1
    assert client.post(edit, {**reviewed, "review_order": "on"}).status_code == 302
    assert offered_marker_panels().filter(panel=panel).exists()

    history = client.get(url("marker-panel", "history", panel)).content.decode()
    assert "Reviewed the restored marker" in history
    assert history.index(first.stain.name) < history.index(second.stain.name)
    newest = history[history.index("Revision 2") :]
    assert newest.index(second.stain.name) < newest.index(first.stain.name)


def test_changed_revision_is_refused_and_stale_panel_can_be_retired(
    client, keeper, marker_setup, marker_revisions
):
    client.force_login(keeper)
    _, panel = marker_setup
    first, second = marker_revisions
    edit = url("marker-panel", "edit", panel)
    data = {
        "name": panel.name,
        "expected_revision": panel.revision,
        "marker_evidence": evidence(client.get(edit)),
        "is_active": "on",
        "reason": "Panel reviewed",
        position_field(first): "1",
        position_field(second): "2",
    }
    stain = services.update_stain(
        actor=keeper,
        stain_id=first.stain_id,
        expected_revision=1,
        reason="Changed setup wording",
        name="Updated example antibody",
    )
    refused = client.post(edit, data)
    assert b"Choose the current revision of each active marker." in refused.content
    assert b"Updated example antibody, revision 2" in refused.content
    assert position_field(current_revision(stain)) not in refused.context["form"].fields
    assert panel.revisions.count() == 1

    fresh = client.get(edit)
    assert "review_order" in fresh.context["form"].fields
    retire = {
        **data,
        "marker_evidence": evidence(fresh),
        "is_active": "",
        "reason": "Stale setup retired",
    }
    del retire[position_field(first)]
    assert client.post(edit, retire).status_code == 302
    saved = current_marker_panel(panel)
    assert not saved.is_active
    assert list(saved.members.values_list("stain_revision_id", flat=True)) == [first.pk, second.pk]


def test_setup_permission_revoked_between_opening_and_saving(client, keeper, marker_setup):
    client.force_login(keeper)
    choice, panel = marker_setup
    data = {"name": "Changed name", "expected_revision": 1, "reason": "Later edit"}
    panel_edit = url("marker-panel", "edit", panel)
    choice_edit = url("marker-choice", "edit", choice)
    choice_form = client.get(choice_edit)
    panel_form = client.get(panel_edit)
    assert choice_form.status_code == panel_form.status_code == 200
    group, _ = Group.objects.get_or_create(name="billing")
    keeper.groups.set([group])
    assert client.post(choice_edit, {**data, "is_active": "on", "position": "2"}).status_code == 403
    assert (
        client.post(panel_edit, {**data, "marker_evidence": evidence(panel_form)}).status_code
        == 403
    )
    assert choice.revisions.count() == panel.revisions.count() == 1


def test_stain_marker_details_are_internal_and_can_be_cleared(client, keeper):
    client.force_login(keeper)
    response = client.post(
        url("stain", "create"),
        {
            "name": "Synthetic example marker",
            "code": "DEMO-IHC",
            "kind": "ihc",
            "clone": "Example clone",
            "supplier": "Example supplier",
            "protocol_note": "Internal setup example",
            "note": "Separate general note",
            "needs_control": "on",
        },
    )
    assert response.status_code == 302
    stain = Stain.objects.get(code="DEMO-IHC")
    original = current_revision(stain)
    assert b"Internal setup example" in client.get(response.url).content
    path = url("stain", "edit", stain)
    change = {
        "name": stain.name,
        "kind": "special",
        "expected_revision": stain.revision,
        "is_active": "on",
        "clone": stain.clone,
        "supplier": stain.supplier,
        "protocol_note": stain.protocol_note,
        "reason": "Laboratory changed the kind",
        "note": stain.note,
        "needs_control": "on",
    }
    response = client.post(path, change)
    assert response.status_code == 200
    for field in ("clone", "supplier", "protocol_note"):
        assert field in response.context["form"].errors
        assert response.context["form"][field].value() == change[field]
    for field in ("clone", "supplier", "protocol_note"):
        change[field] = ""
    assert client.post(path, change).status_code == 302
    stain.refresh_from_db()
    assert stain.needs_control and stain.note == "Separate general note"
    assert current_revision(stain).data["format"] == "pl.stain-revision/1"
    page = client.get(url("stain", "detail", stain))
    assert "Protocol note" not in dict(page.context["facts"])
    page = client.get(reverse("catalog:stain-revision", args=[stain.pk, original.sequence]))
    for text in (
        b"Example clone",
        b"Example supplier",
        b"Internal setup example",
        b"Separate general note",
    ):
        assert text in page.content
