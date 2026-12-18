import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from catalog.models import CaseType, Fixative, Priority, SexValue
from catalog.services import CHANGED
from core.models import AuditEvent

from .conftest import KEEPERS, READ_ONLY
from .kinds import ALL, CASE_TYPE, IDS, PRIORITY, PROCEDURE, SEX_VALUE, STAIN

LISTS = (
    "catalog:case-type-list",
    "catalog:procedure-list",
    "catalog:fixative-list",
    "catalog:priority-list",
    "catalog:sex-value-list",
    "catalog:stain-list",
)


@pytest.mark.parametrize("route", LISTS)
def test_every_staff_role_reads_each_list(client, make_user, route, surgical, priorities):
    for role in (*KEEPERS, *READ_ONLY):
        client.force_login(make_user(f"u-{role}", role))
        response = client.get(reverse(route))
        assert response.status_code == 200, role
        assert b"Reference data" in response.content


def test_record_page_and_edit(client, keeper, surgical):
    client.force_login(keeper)
    page = client.get(reverse("catalog:case-type-detail", args=[surgical.pk]))
    assert page.status_code == 200
    assert b"Edit case type" in page.content
    response = client.post(
        reverse("catalog:case-type-edit", args=[surgical.pk]),
        {
            "name": "Surgical pathology (main)",
            "kind": "surgical",
            "prefix": "s",
            "is_active": "on",
            "expected_revision": "1",
            "reason": "Renamed for the new building",
        },
    )
    assert response.status_code == 302
    surgical.refresh_from_db()
    assert surgical.name == "Surgical pathology (main)"
    assert surgical.revision == 2
    page = client.get(reverse("catalog:case-type-detail", args=[surgical.pk]))
    assert b"Renamed for the new building" in page.content


def test_create_page(client, keeper):
    client.force_login(keeper)
    assert client.get(reverse("catalog:case-type-create")).status_code == 200
    response = client.post(
        reverse("catalog:case-type-create"),
        {"name": "Consultation", "code": "consult", "kind": "consultation", "prefix": "c"},
    )
    assert response.status_code == 302
    created = CaseType.objects.get(code="CONSULT")
    assert created.prefix == "C"


@pytest.mark.parametrize("action", ["create", "edit"])
def test_case_type_kind_hint_explains_when_the_kind_becomes_fixed(client, keeper, surgical, action):
    client.force_login(keeper)
    args = [surgical.pk] if action == "edit" else []
    response = client.get(reverse(f"catalog:case-type-{action}", args=args))
    assert response.status_code == 200
    hint = response.context["form"]["kind"].help_text
    assert "intraoperative consultation receipt on any case of this type" in hint
    assert "A voided receipt still counts." in hint
    assert hint.encode() in response.content


# Every kind: access

everything = pytest.mark.parametrize("kind", ALL, ids=IDS)


def pages(kind, record):
    return {
        "list": reverse(f"{kind.route}-list"),
        "detail": reverse(f"{kind.route}-detail", args=[record.pk]),
        "create": reverse(f"{kind.route}-create"),
        "edit": reverse(f"{kind.route}-edit", args=[record.pk]),
    }


def valid_edit(kind, record, **extra):
    data = {
        "name": "Changed name",
        "is_active": "on",
        "expected_revision": str(record.revision),
        "reason": "Changed in a test",
    }
    if kind is CASE_TYPE:
        data |= {"kind": "surgical", "prefix": record.prefix}
    if kind in (PRIORITY, SEX_VALUE):
        data["position"] = str(record.position)
    if kind is STAIN:
        data["kind"] = record.kind
    return {**data, **extra}


def valid_create(kind, **extra):
    data = {"name": "Brand new", "code": "brandnew"}
    if kind is CASE_TYPE:
        data |= {"kind": "surgical", "prefix": "bn"}
    if kind in (PRIORITY, SEX_VALUE):
        data["position"] = "40"
    if kind is STAIN:
        data["kind"] = "ihc"
    return {**data, **extra}


@everything
@pytest.mark.parametrize("role", KEEPERS)
def test_keepers_open_and_save_the_forms(client, make_user, kind, role, existing):
    record = existing[kind.key]
    page = pages(kind, record)
    client.force_login(make_user(f"keeper-{role}", role))
    assert client.get(page["create"]).status_code == 200
    assert client.get(page["edit"]).status_code == 200
    assert client.post(page["create"], valid_create(kind)).status_code == 302
    assert kind.model.objects.filter(code="BRANDNEW").exists()
    assert client.post(page["edit"], valid_edit(kind, record)).status_code == 302
    record.refresh_from_db()
    assert record.name == "Changed name" and record.revision == 2


@everything
@pytest.mark.parametrize("role", READ_ONLY)
def test_other_staff_roles_read_but_cannot_open_or_post_the_forms(
    client, make_user, kind, role, existing
):
    record = existing[kind.key]
    page = pages(kind, record)
    client.force_login(make_user(f"reader-{role}", role))
    assert client.get(page["list"]).status_code == 200
    assert client.get(page["detail"]).status_code == 200
    for name in ("create", "edit"):
        assert client.get(page[name]).status_code == 403, name
    assert client.post(page["create"], valid_create(kind)).status_code == 403
    assert client.post(page["edit"], valid_edit(kind, record)).status_code == 403
    record.refresh_from_db()
    assert record.revision == 1 and not kind.model.objects.filter(code="BRANDNEW").exists()
    assert not AuditEvent.objects.exists()


@everything
def test_every_staff_role_sees_the_record_page_and_only_keepers_see_the_edit_link(
    client, make_user, kind, existing
):
    record = existing[kind.key]
    page = pages(kind, record)
    for role in (*KEEPERS, *READ_ONLY):
        client.force_login(make_user(f"u-{role}", role))
        response = client.get(page["detail"])
        assert response.status_code == 200, role
        assert (page["edit"].encode() in response.content) == (role in KEEPERS), role


@everything
def test_portal_accounts_are_refused_every_page(client, portal_user, kind, existing):
    record = existing[kind.key]
    page = pages(kind, record)
    client.force_login(portal_user)
    for name, url in page.items():
        assert client.get(url).status_code == 403, name
    assert client.post(page["create"], valid_create(kind)).status_code == 403
    assert client.post(page["edit"], valid_edit(kind, record)).status_code == 403
    assert not AuditEvent.objects.exists()


@everything
def test_visitors_are_sent_to_sign_in(client, kind, existing):
    record = existing[kind.key]
    for url in pages(kind, record).values():
        response = client.get(url)
        assert response.status_code == 302 and reverse("account_login") in response["Location"]
    assert client.post(pages(kind, record)["create"], valid_create(kind)).status_code == 302
    assert not AuditEvent.objects.exists()
    assert not kind.model.objects.filter(code="BRANDNEW").exists()


@everything
def test_a_missing_record_is_not_found(client, keeper, kind, existing):
    client.force_login(keeper)
    assert client.get(reverse(f"{kind.route}-detail", args=[999999])).status_code == 404
    assert client.get(reverse(f"{kind.route}-edit", args=[999999])).status_code == 404


# Forms


def test_create_form_shows_errors_inline_and_keeps_what_was_typed(client, keeper, surgical):
    client.force_login(keeper)
    typed = {
        "name": "Typed name kept",
        "code": "typedcode",
        "kind": "consultation",
        "prefix": "abcd",
    }
    response = client.post(reverse("catalog:case-type-create"), typed)
    assert response.status_code == 200
    assert response.context["form"].errors["prefix"]
    assert b"Typed name kept" in response.content
    assert b"TYPEDCODE" in response.content or b"typedcode" in response.content
    assert b"at most 3 characters" in response.content
    assert CaseType.objects.count() == 1
    assert not AuditEvent.objects.exists()


def test_create_form_says_a_prefix_is_taken(client, keeper, surgical):
    client.force_login(keeper)
    response = client.post(
        reverse("catalog:case-type-create"),
        {"name": "Another", "code": "other", "kind": "surgical", "prefix": "s"},
    )
    assert response.status_code == 200
    assert b"Another case type already uses this prefix." in response.content
    assert b'value="Another"' in response.content


def test_create_form_names_a_taken_name_and_an_empty_post_says_what_is_missing(
    client, keeper, formalin
):
    client.force_login(keeper)
    url = reverse("catalog:fixative-create")
    response = client.post(url, {"name": "10% neutral BUFFERED formalin", "code": "other"})
    assert response.status_code == 200
    assert b"Another active fixative already has this name." in response.content
    empty = client.post(url, {})
    assert empty.status_code == 200
    assert empty.context["form"].errors.keys() >= {"name", "code"}
    assert Fixative.objects.count() == 1


@pytest.mark.parametrize("kind", [PRIORITY, SEX_VALUE], ids=["priority", "sex_value"])
def test_create_form_refuses_a_position_out_of_range_inline(client, keeper, kind):
    client.force_login(keeper)
    response = client.post(reverse(f"{kind.route}-create"), valid_create(kind, position="1000"))
    assert response.status_code == 200 and response.context["form"].errors["position"]
    assert not kind.model.objects.exists()


@everything
def test_edit_form_has_no_code_field_and_a_changed_code_is_ignored(client, keeper, kind, existing):
    record = existing[kind.key]
    url = reverse(f"{kind.route}-edit", args=[record.pk])
    client.force_login(keeper)
    page = client.get(url)
    assert "code" not in page.context["form"].fields
    assert b'name="code"' not in page.content
    assert record.code.encode() in page.content  # shown, not editable
    response = client.post(url, valid_edit(kind, record, code="HIJACK"))
    assert response.status_code == 302
    record.refresh_from_db()
    assert record.code != "HIJACK" and record.name == "Changed name"


@everything
def test_edit_page_of_a_stale_form_shows_the_changed_message_and_keeps_typing(
    client, keeper, kind, existing
):
    record = existing[kind.key]
    drawn = valid_edit(kind, record, name="Typed on the old page")
    kind.change(keeper, record, name="Changed meanwhile")
    client.force_login(keeper)
    response = client.post(reverse(f"{kind.route}-edit", args=[record.pk]), drawn)
    assert response.status_code == 200
    assert CHANGED[kind.model].encode() in response.content
    assert b"Typed on the old page" in response.content
    record.refresh_from_db()
    assert record.name == "Changed meanwhile" and record.revision == 2


def test_a_stale_form_that_also_has_its_own_errors_still_says_so(client, keeper, surgical):
    drawn = valid_edit(CASE_TYPE, surgical, prefix="toolong", reason="")
    CASE_TYPE.change(keeper, surgical, name="Changed meanwhile")
    client.force_login(keeper)
    response = client.post(reverse("catalog:case-type-edit", args=[surgical.pk]), drawn)
    assert response.status_code == 200
    assert CHANGED[CaseType].encode() in response.content


def test_edit_without_a_reason_or_a_change_is_refused_inline(client, keeper, punch):
    client.force_login(keeper)
    url = reverse("catalog:procedure-edit", args=[punch.pk])
    no_reason = client.post(url, valid_edit(PROCEDURE, punch, reason=""))
    assert no_reason.status_code == 200 and no_reason.context["form"].errors["reason"]
    unchanged = client.post(url, valid_edit(PROCEDURE, punch, name=punch.name))
    assert unchanged.status_code == 200
    assert b"Change at least one detail before saving." in unchanged.content
    punch.refresh_from_db()
    assert punch.revision == 1 and not AuditEvent.objects.exists()


def test_the_prefix_is_refused_inline_once_a_case_uses_it(client, keeper, surgical):
    from catalog.usage import _PREFIX_USES, register_prefix_use

    def used(case_type_id):
        return True

    register_prefix_use(used)
    try:
        client.force_login(keeper)
        response = client.post(
            reverse("catalog:case-type-edit", args=[surgical.pk]),
            valid_edit(CASE_TYPE, surgical, prefix="x"),
        )
    finally:
        _PREFIX_USES.remove(used)
    assert response.status_code == 200
    assert b"This prefix is on cases already" in response.content
    surgical.refresh_from_db()
    assert surgical.prefix == "S"


def test_marking_through_the_form_moves_the_mark(client, keeper, priorities, sex_values):
    client.force_login(keeper)
    rush = priorities["rush"]
    assert (
        client.post(
            reverse("catalog:priority-edit", args=[rush.pk]),
            valid_edit(PRIORITY, rush, is_default="on"),
        ).status_code
        == 302
    )
    assert list(Priority.objects.filter(is_default=True)) == [rush]
    male = sex_values["male"]
    assert (
        client.post(
            reverse("catalog:sex-value-edit", args=[male.pk]),
            valid_edit(SEX_VALUE, male, means_unknown="on"),
        ).status_code
        == 302
    )
    assert list(SexValue.objects.filter(means_unknown=True)) == [male]


def test_unticking_the_mark_or_retiring_the_holder_is_refused_inline(client, keeper, priorities):
    client.force_login(keeper)
    routine = priorities["routine"]
    url = reverse("catalog:priority-edit", args=[routine.pk])
    response = client.post(url, valid_edit(PRIORITY, routine))  # no is_default: unticked
    assert response.status_code == 200
    assert b"One priority stays the default." in response.content
    retire = valid_edit(PRIORITY, routine, is_default="on")
    del retire["is_active"]
    response = client.post(url, retire)
    assert response.status_code == 200
    assert b"The default priority stays active." in response.content
    routine.refresh_from_db()
    assert routine.is_default and routine.is_active and routine.revision == 1


def test_creating_a_default_through_the_form_moves_the_mark(client, keeper, priorities):
    client.force_login(keeper)
    response = client.post(
        reverse("catalog:priority-create"),
        valid_create(PRIORITY, code="urgent", name="Urgent", is_default="on"),
    )
    assert response.status_code == 302
    assert list(Priority.objects.filter(is_default=True).values_list("code", flat=True)) == [
        "URGENT"
    ]
    assert Priority.objects.get(code="ROUTINE").revision == 2


# Lists


def bulk(kind, count, start=0):
    rows = []
    for number in range(start, start + count):
        values = {"code": f"BULK{number}", "name": f"Bulk record {number:03d}"}
        if kind is CASE_TYPE:
            values |= {
                "kind": "surgical",
                "prefix": "".join(chr(65 + (number // 26**i) % 26) for i in range(3)),
            }
        if kind is STAIN:
            values["kind"] = "special"
        rows.append(kind.model(**values))
    kind.model.objects.bulk_create(rows)


@everything
def test_a_list_page_keeps_its_query_budget_with_more_rows_than_one_page(
    client, keeper, kind, existing
):
    client.force_login(keeper)
    url = reverse(f"{kind.route}-list")
    bulk(kind, 3)
    with CaptureQueriesContext(connection) as few:
        assert client.get(url).status_code == 200
    bulk(kind, 120, start=10)
    with CaptureQueriesContext(connection) as many:
        response = client.get(url)
    assert response.status_code == 200
    assert kind.model.objects.count() > 100
    assert len(many) <= len(few) + 1, (len(few), len(many))
    assert len(many) <= 25


@everything
def test_a_list_page_filters_by_status_and_search(client, keeper, kind, existing):
    record = existing[kind.key]
    other = kind.make(keeper, code="FINDME", name="Findable thing", **kind.extra)
    kind.change(keeper, other, is_active=False)
    client.force_login(keeper)
    url = reverse(f"{kind.route}-list")
    retired_only = client.get(url, {"active": "no"})
    assert b"Findable thing" in retired_only.content
    active_only = client.get(url, {"active": "yes"})
    assert (
        b"Findable thing" not in active_only.content and record.name.encode() in active_only.content
    )
    found = client.get(url, {"q": "findme", "active": "all"})
    assert b"Findable thing" in found.content


# Record page


@everything
def test_a_retired_record_shows_the_retired_notice_and_an_active_one_does_not(
    client, keeper, kind, existing
):
    record = existing[kind.key]
    page = pages(kind, record)
    client.force_login(keeper)
    notice = f"This {kind.model._meta.verbose_name} is retired.".encode()
    assert notice not in client.get(page["detail"]).content
    assert notice not in client.get(page["edit"]).content
    kind.change(keeper, record, is_active=False)
    assert notice in client.get(page["detail"]).content
    assert notice in client.get(page["edit"]).content


def test_history_shows_each_change_with_its_label_value_and_reason(client, keeper, surgical):
    surgical = CASE_TYPE.change(keeper, surgical, reason="Moved to the new numbering", prefix="x")
    CASE_TYPE.change(keeper, surgical, reason="Now covers consults", kind="consultation")
    client.force_login(keeper)
    page = client.get(reverse("catalog:case-type-detail", args=[surgical.pk]))
    content = page.content.decode()
    assert "Case number prefix" in content
    assert "Moved to the new numbering" in content and "Now covers consults" in content
    assert "Consultation" in content and "Surgical pathology" in content  # kind shown by label
    assert "consultation</" not in content.replace("Consultation", "")  # not the stored value
    assert "keeper" in content


def test_history_names_the_default_mark_and_both_records_it_moved_between(
    client, keeper, priorities
):
    PRIORITY.change(keeper, priorities["rush"], reason="Rush is the new default", is_default=True)
    client.force_login(keeper)
    new = client.get(reverse("catalog:priority-detail", args=[priorities["rush"].pk]))
    old = client.get(reverse("catalog:priority-detail", args=[priorities["routine"].pk]))
    for page in (new, old):
        assert b"Default for new cases" in page.content
        assert b"Rush is the new default" in page.content
    assert b"Priority changed" in old.content


def test_history_of_a_new_record_says_it_was_added_with_its_reason(client, keeper):
    created = SEX_VALUE.make(keeper, code="X", name="Another", reason="Requested by billing")
    client.force_login(keeper)
    page = client.get(reverse("catalog:sex-value-detail", args=[created.pk]))
    assert b"Sex value added" in page.content and b"Requested by billing" in page.content


def test_the_sex_value_history_names_the_unknown_mark(client, keeper, sex_values):
    SEX_VALUE.change(
        keeper, sex_values["male"], reason="Male now stands for unknown", means_unknown=True
    )
    client.force_login(keeper)
    page = client.get(reverse("catalog:sex-value-detail", args=[sex_values["unknown"].pk]))
    assert b"Means unknown" in page.content
