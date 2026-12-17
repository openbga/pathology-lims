"""The register's routes enforce custody evidence and fresh staff authority."""

from html import escape

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounts.models import User
from accounts.roles import ROLES
from clients.models import Client
from custody.models import LocationKind
from custody.services import create_location, update_location
from referrals import directory
from referrals.models import Laboratory, LaboratoryRevision

pytestmark = pytest.mark.django_db
LIST = reverse("referrals:laboratory-list")
CREATE = reverse("referrals:laboratory-create")
ADDRESS = "12 Synthetic Quay\nMarle-sur-Rive\nQuébec\nCanada"


def detail(lab, **kwargs):
    return reverse("referrals:laboratory-detail", args=[lab.pk], **kwargs)


def edit(lab):
    return reverse("referrals:laboratory-edit", args=[lab.pk])


def account(username, role=None, **kwargs):
    user = User.objects.create_user(username, f"{username}@example.invalid", **kwargs)
    if role:
        user.groups.add(Group.objects.get_or_create(name=role)[0])
    return user


@pytest.fixture
def supervisor():
    return account("example-supervisor", "supervisor")


def place(actor, code="UI-PLACE", kind=LocationKind.EXTERNAL):
    return create_location(actor=actor, code=code, name=f"Example {code}", kind=kind)


def add_lab(actor, location=None, code="UI-LAB", name="Example Bay Laboratory", *, active=True):
    location = location or place(actor)
    return directory.create_laboratory(
        actor=actor,
        code=code,
        name=name,
        address=ADDRESS,
        location_revision_id=location.revisions.get(revision=location.revision).pk,
        is_active=active,
    )


def change_place(actor, location, **changes):
    return update_location(
        actor=actor,
        location_id=location.pk,
        expected_revision=location.revision,
        **(
            {"name": location.name, "kind": location.kind, "is_active": location.is_active}
            | changes
        ),
        reason="Example location correction.",
    )


def submitted(response, **changes):
    form = response.context["form"]
    return {name: form[name].value() for name in form.fields} | changes


@pytest.mark.parametrize("role", ROLES)
def test_all_staff_read_and_only_keepers_open_or_post_forms(client, supervisor, role):
    lab = add_lab(supervisor)
    client.force_login(account(f"example-reader-{role}", role))
    page = client.get(LIST)
    assert page.status_code == 200
    assert b"Example Bay Laboratory" in page.content
    result = client.get(detail(lab))
    assert result.status_code == 200
    assert b"Revision history" in result.content
    assert "no-store" in result["Cache-Control"]
    can_manage = role in {"supervisor", "admin"}
    assert (f'href="{CREATE}"'.encode() in page.content) is can_manage
    assert (f'href="{edit(lab)}"'.encode() in result.content) is can_manage
    for url in (CREATE, edit(lab)):
        assert client.get(url).status_code == (200 if can_manage else 403)
        if not can_manage:
            assert client.post(url, {"name": "Example unauthorized edit"}).status_code == 403
    assert LaboratoryRevision.objects.count() == 1


def test_portal_unassigned_and_signed_out_accounts_are_separate(client, supervisor):
    lab = add_lab(supervisor)
    portal = account("example-portal", client=Client.objects.create(name="Example Lake Clinic"))
    for url in (LIST, detail(lab), CREATE, edit(lab)):
        assert client.get(url).status_code == 302
        client.force_login(portal)
        assert client.get(url).status_code == 403
        client.logout()
    client.force_login(account("example-unassigned"))
    assert client.get(LIST).status_code == 403
    client.force_login(portal)
    assert client.post(CREATE, {}).status_code == 403
    assert client.post(edit(lab), {}).status_code == 403
    assert LaboratoryRevision.objects.count() == 1


def test_create_uses_an_unused_current_outside_location_and_permanent_code(client, supervisor):
    client.force_login(supervisor)
    empty = client.get(CREATE)
    assert b"No outside locations available" in empty.content
    assert b"Outside the laboratory" in empty.content
    location = place(supervisor)
    used = place(supervisor, "UI-USED")
    add_lab(supervisor, used, code="UI-USED")
    internal = place(supervisor, "UI-BENCH", kind=LocationKind.BENCH)
    inactive = change_place(supervisor, place(supervisor, "UI-RETIRED"), is_active=False)
    page = client.get(CREATE, headers={"X-VR-Form": "1"})
    assert b"data-vr-form-page" in page.content
    assert [label for _, label in page.context["form"].fields["location_revision_id"].choices] == [
        "Choose an outside location",
        f"{location} · revision 1",
    ]
    data = {"name": "Example Harbour Laboratory", "code": " harbour-01 ", "address": ADDRESS}
    for unavailable in (used, internal, inactive):
        bad = client.post(
            CREATE, data | {"location_revision_id": unavailable.revisions.latest("revision").pk}
        )
        assert bad.context["form"].has_error("location_revision_id")
        assert bad.context["form"]["address"].value() == ADDRESS
    assert Laboratory.objects.count() == 1
    saved = client.post(CREATE, data | {"location_revision_id": location.revisions.get().pk})
    lab = Laboratory.objects.get(code="HARBOUR-01")
    assert saved.status_code == 302 and saved["Location"] == detail(lab)
    assert (lab.name, lab.address, lab.location_id, lab.revision) == (
        data["name"],
        ADDRESS,
        location.pk,
        1,
    )
    assert lab.revisions.get().actor_id == supervisor.pk


def test_native_textarea_lengths_count_one_character_per_line_break(client, supervisor):
    location = place(supervisor)
    client.force_login(supervisor)
    native_text = f"{'X' * 500}\r\n{'Y' * 499}"
    canonical = native_text.replace("\r\n", "\n")
    created = client.post(
        CREATE,
        {
            "code": "UI-NATIVE",
            "name": "Example Native Form Laboratory",
            "address": native_text,
            "location_revision_id": location.revisions.get().pk,
        },
    )
    assert created.status_code == 302
    lab = Laboratory.objects.get(code="UI-NATIVE")
    assert lab.address == canonical and len(canonical) == 1000
    modal = client.get(edit(lab), headers={"X-VR-Form": "1"})
    too_long = client.post(edit(lab), submitted(modal, reason=native_text + "Z"))
    assert too_long.context["form"].has_error("reason", "max_length")
    saved = client.post(edit(lab), submitted(modal, is_active=False, reason=native_text))
    assert saved.status_code == 302
    retired = lab.revisions.get(revision=2)
    assert not retired.is_active and retired.reason == canonical


def test_edit_validates_and_appends_attributed_history_with_permanent_keys(client, supervisor):
    lab = add_lab(supervisor)
    other = place(supervisor, "UI-OTHER")
    client.force_login(supervisor)
    before = client.get(edit(lab))
    assert "code" not in before.context["form"].fields
    assert "location_revision_id" not in before.context["form"].fields
    reason = "Example correction to registered address."
    values = submitted(before, name="Example Basin Laboratory", reason="")
    missing = client.post(edit(lab), values)
    assert missing.context["form"].has_error("reason", "required")
    assert missing.context["form"]["name"].value() == values["name"]
    result = client.post(
        edit(lab),
        values
        | {"reason": reason, "code": "OTHER", "location_revision_id": other.revisions.get().pk},
    )
    assert result.status_code == 302
    lab.refresh_from_db()
    assert lab.code == "UI-LAB" and lab.location_id != other.pk and lab.revision == 2
    revisions = list(lab.revisions.order_by("revision"))
    assert [r.name for r in revisions] == ["Example Bay Laboratory", values["name"]]
    assert revisions[-1].actor_id == revisions[-1].audit_event.actor_id == supervisor.pk
    assert revisions[-1].reason == revisions[-1].audit_event.reason == reason
    rendered = client.get(detail(lab))
    assert all(
        name.encode() in rendered.content for name in [revisions[0].name, values["name"], reason]
    )


def test_place_change_rejects_an_open_form_and_refresh_requires_an_explicit_save(
    client, supervisor
):
    lab = add_lab(supervisor)
    client.force_login(supervisor)
    evidence = submitted(client.get(edit(lab)), reason="Example review.")
    current = change_place(supervisor, lab.location, name="Example Cove location")
    stale = client.post(edit(lab), evidence | {"name": "Example retained draft"})
    assert b"Reload this form" in stale.content
    assert stale.context["form"]["name"].value() == "Example retained draft"
    assert stale.context["no_submit"]
    assert LaboratoryRevision.objects.count() == 1
    shown = client.get(detail(lab))
    assert b"Location needs review" in shown.content and b"Example Cove location" in shown.content
    current_form = client.get(edit(lab))
    assert (
        b"Reviewed location" in current_form.content and b"Current location" in current_form.content
    )
    assert (
        client.post(edit(lab), submitted(current_form, reason="Example re-review.")).status_code
        == 302
    )
    lab.refresh_from_db()
    assert lab.location_revision.revision == current.revision
    assert b"Location needs review" not in client.get(detail(lab)).content
    no_change = client.post(
        edit(lab), submitted(client.get(edit(lab)), reason="Example no change.")
    )
    assert b"Change at least one detail before saving." in no_change.content
    assert LaboratoryRevision.objects.count() == 2


@pytest.mark.parametrize("change", [{"is_active": False}, {"kind": LocationKind.OFFICE}])
def test_unavailable_place_allows_retirement_and_restoration_requires_review(
    client, supervisor, change
):
    lab = add_lab(supervisor)
    client.force_login(supervisor)
    original = client.get(edit(lab))
    unavailable = change_place(supervisor, lab.location, **change)
    stale = client.post(
        edit(lab), submitted(original, address="Example unsaved", reason="Example edit.")
    )
    assert stale.context["stale"] and stale.context["form"]["address"].value() == "Example unsaved"
    record = client.get(detail(lab))
    assert (
        b"Location unavailable" in record.content
        and b"Retire referral laboratory" in record.content
    )
    retirement = client.get(edit(lab))
    assert set(retirement.context["form"].fields) == {"evidence", "reason"}
    values = submitted(retirement, reason="Example retirement.")
    invalid = client.post(
        edit(lab), values | {"name": "Example unavailable edit", "is_active": "on"}
    )
    assert (
        invalid.status_code == 200
        and b"Retirement is the only change available." in invalid.content
    )
    assert LaboratoryRevision.objects.count() == 1
    assert client.post(edit(lab), values).status_code == 302
    lab.refresh_from_db()
    assert not lab.is_active and lab.location_revision.revision == 1
    assert f'href="{edit(lab)}"'.encode() not in client.get(detail(lab)).content
    closed = client.get(edit(lab))
    assert closed.context["no_submit"]
    assert (
        client.post(edit(lab), submitted(closed, reason="Attempted restoration.")).status_code
        == 200
    )
    reopened = change_place(supervisor, unavailable, is_active=True, kind=LocationKind.EXTERNAL)
    reminder = client.get(detail(lab))
    assert b"Location needs review" in reminder.content
    current = client.get(edit(lab))
    assert (
        client.post(
            edit(lab), submitted(current, is_active="on", reason="Example restoration.")
        ).status_code
        == 302
    )
    lab.refresh_from_db()
    assert lab.is_active and lab.location_revision.revision == reopened.revision


def test_post_cannot_reuse_another_entrys_evidence_or_a_removed_role(
    client, supervisor, monkeypatch
):
    lab = add_lab(supervisor)
    other = add_lab(supervisor, place(supervisor, "EX-PLACE"), code="EX-OTHER")
    client.force_login(supervisor)
    other_state = submitted(client.get(edit(other)), name="Wrong entry", reason="Example reason.")
    response = client.post(edit(lab), other_state)
    assert response.context["stale"]
    first = submitted(client.get(edit(lab)), name="Example new name", reason="Example reason.")
    original = directory.update_laboratory

    def resign_before_write(**values):
        supervisor.groups.remove(Group.objects.get(name="supervisor"))
        return original(**values)

    monkeypatch.setattr(directory, "update_laboratory", resign_before_write)
    assert client.post(edit(lab), first).status_code == 403
    assert LaboratoryRevision.objects.count() == 2


def test_search_sort_paging_and_return_links_are_stable(
    client, supervisor, django_assert_max_num_queries
):
    client.force_login(supervisor)
    assert b"No referral laboratories yet" in client.get(LIST).content
    for number in range(27):
        code = f"UI-LAB-{number:02}"
        add_lab(supervisor, place(supervisor, code), code=code)
    retired = add_lab(supervisor, place(supervisor, "UI-RETIRED"), code="UI-RETIRED", active=False)
    filters = "q=Qu%C3%A9bec&active=yes&sort=code&per_page=25"
    query = f"{filters}&page=2"
    with django_assert_max_num_queries(45) as partial_queries:
        page = client.get(f"{LIST}?{query}")
    with django_assert_max_num_queries(len(partial_queries)):
        full_page = client.get(f"{LIST}?{filters}&page=1")
    assert [row.code for row in full_page.context["page_obj"]] == [
        f"UI-LAB-{number:02}" for number in range(25)
    ]
    rows = list(page.context["page_obj"])
    assert [row.code for row in rows] == ["UI-LAB-25", "UI-LAB-26"]
    first_link = detail(rows[0], query={"list": query})
    assert escape(first_link).encode() in page.content
    record = client.get(first_link)
    assert escape(f"{LIST}?{query}").encode() in record.content
    assert b"referrals-laboratory-detail" in record.content
    filtered = client.get(f"{LIST}?active=no")
    assert list(filtered.context["page_obj"]) == [retired]
    reversed_page = client.get(f"{LIST}?active=yes&sort=-code")
    assert reversed_page.context["page_obj"][0].code == "UI-LAB-26"
    assert client.get(f"{LIST}?active=bogus").context["page_obj"].paginator.count == 0
    assert client.get(f"{LIST}?per_page=11").status_code == 400
    assert b"No referral laboratories match these filters" in client.get(f"{LIST}?q=none").content


def test_racing_place_edit_redraws_current_location_and_keeps_input(
    client, supervisor, monkeypatch
):
    lab = add_lab(supervisor)
    client.force_login(supervisor)
    values = submitted(
        client.get(edit(lab)), name="Example retained draft", reason="Example review."
    )
    original = directory.update_laboratory

    def change_place_then_write(**changes):
        change_place(supervisor, lab.location, name="Example racing location change")
        return original(**changes)

    monkeypatch.setattr(directory, "update_laboratory", change_place_then_write)
    stale = client.post(edit(lab), values, headers={"X-VR-Form": "1"})
    assert stale.context["stale"] and stale.context["no_submit"]
    assert b"Example racing location change" in stale.content
    assert stale.context["form"]["name"].value() == values["name"]
    assert LaboratoryRevision.objects.count() == 1
