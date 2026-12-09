"""The stain and procedure catalog: its revisions, the database rules that keep them, what the
selectors offer and the pages that show them. The tests every list shares (authorization, audit,
stale saves, codes, names, the default mark) run for stains in test_services, test_marks and
test_views through `kinds.STAIN`."""

import hashlib
import importlib
import json
import re
import threading

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from catalog import revisions, selectors, services
from catalog.models import Stain, StainRevision
from core.audit import record_event

from .conftest import KEEPERS, READ_ONLY

pytestmark = pytest.mark.django_db


def sequences(stain):
    return list(stain.revisions.order_by("sequence").values_list("sequence", flat=True))


def message_dict(call):
    with pytest.raises(ValidationError) as caught:
        call()
    return caught.value.message_dict


def independent_sha(data):
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def edit(actor, stain, reason="Changed", **data):
    stain.refresh_from_db()
    return services.update_stain(
        actor=actor,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason=reason,
        **data,
    )


@pytest.fixture
def stain(keeper):
    return services.create_stain(
        actor=keeper,
        code="gms",
        name="Grocott methenamine silver",
        kind="special",
        needs_control=True,
        note="Fungi",
        reason="Added for the fungal work-up",
    )


# 1. Revisions


def test_creating_a_stain_writes_revision_one(keeper, stain):
    (revision,) = stain.revisions.all()
    assert revision.sequence == 1
    assert revision.data == {
        "format": "pl.stain-revision/1",
        "stain": {
            "id": stain.pk,
            "code": "GMS",
            "name": "Grocott methenamine silver",
            "kind": "special",
            "needs_control": True,
            "note": "Fungi",
        },
    }
    assert revision.data_sha256 == revisions.checksum(revision.data)
    assert revision.data_sha256 == independent_sha(revision.data)
    assert revision.created_by == keeper
    assert revision.reason == "Added for the fungal work-up"


def test_a_stain_created_without_a_reason_still_has_its_revision(keeper):
    created = services.create_stain(actor=keeper, code="X", name="Bare", kind="other")
    (revision,) = created.revisions.all()
    assert revision.sequence == 1 and revision.reason == ""


def test_the_checksum_is_taken_over_canonical_json_with_non_ascii_text_kept(keeper):
    created = services.create_stain(
        actor=keeper, code="UML", name="Müller Ångström", kind="other", note='say "hi"'
    )
    (revision,) = created.revisions.all()
    assert revision.data["stain"]["name"] == "Müller Ångström"
    assert revision.data_sha256 == independent_sha(revision.data)
    assert revisions.canonical(revision.data).startswith('{"format":"pl.stain-revision/1","stain"')


@pytest.mark.parametrize(
    "field, value",
    [
        ("name", "Grocott silver"),
        ("kind", "ihc"),
        ("needs_control", False),
        ("note", "Fungi and Pneumocystis"),
    ],
)
def test_a_change_of_what_the_stain_is_writes_the_next_revision(keeper, stain, field, value):
    changed = edit(keeper, stain, reason=f"Changed the {field}", **{field: value})
    revision = changed.revisions.get(sequence=2)
    assert sequences(changed) == [1, 2]
    assert revision.reason == f"Changed the {field}"
    assert revision.created_by == keeper
    assert revision.data["stain"][field] == value
    assert revision.data_sha256 == independent_sha(revision.data)
    assert changed.revisions.get(sequence=1).data["stain"][field] != value


def test_several_changed_details_in_one_save_write_one_revision(keeper, stain):
    edit(keeper, stain, reason="Reworked", name="GMS", note="", needs_control=False)
    assert sequences(stain) == [1, 2]
    data = stain.revisions.get(sequence=2).data["stain"]
    assert (data["name"], data["note"], data["needs_control"]) == ("GMS", "", False)


def test_the_numbers_follow_each_other_and_the_reasons_stay_with_their_revision(keeper, stain):
    edit(keeper, stain, reason="First", name="One")
    edit(keeper, stain, reason="Second", name="Two")
    edit(keeper, stain, reason="Third", note="Three")
    assert sequences(stain) == [1, 2, 3, 4]
    reasons = list(stain.revisions.order_by("sequence").values_list("reason", flat=True))
    assert reasons == ["Added for the fungal work-up", "First", "Second", "Third"]


def test_the_revision_is_written_by_the_actor_who_made_the_change(keeper, make_user, stain):
    other = make_user("other-keeper", "admin")
    edit(other, stain, name="By another keeper")
    assert stain.revisions.get(sequence=2).created_by == other
    assert stain.revisions.get(sequence=1).created_by == keeper


def test_retiring_or_reactivating_writes_no_revision(keeper, stain):
    edit(keeper, stain, reason="Retire", is_active=False)
    edit(keeper, stain, reason="Back", is_active=True)
    stain.refresh_from_db()
    assert stain.revision == 3  # the stain's own counter moved, its content did not
    assert sequences(stain) == [1]


def test_marking_the_default_alone_writes_no_revision(keeper, stain):
    edit(keeper, stain, reason="Make default", is_default=True)
    assert sequences(stain) == [1]


def test_moving_the_default_mark_writes_no_revision_on_either_stain(keeper, stains):
    he, ck7 = stains["he"], stains["ck7"]
    before = (sequences(he), sequences(ck7))
    edit(keeper, ck7, reason="Now the default", is_default=True)
    he.refresh_from_db()
    ck7.refresh_from_db()
    assert (he.is_default, ck7.is_default) == (False, True)
    assert he.revision == 2  # the old holder was saved: its mark went
    assert (sequences(he), sequences(ck7)) == before == ([1], [1])


def test_creating_a_default_stain_writes_only_its_own_first_revision(keeper, stains):
    created = services.create_stain(
        actor=keeper, code="NEWDEF", name="New default", kind="routine", is_default=True
    )
    assert sequences(created) == [1]
    assert sequences(stains["he"]) == [1]
    assert not Stain.objects.get(pk=stains["he"].pk).is_default


def test_a_save_that_changes_nothing_writes_nothing(keeper, stain):
    with pytest.raises(ValidationError, match=services.NO_CHANGE):
        edit(keeper, stain, name=stain.name, kind="special", note="Fungi", needs_control=True)
    assert sequences(stain) == [1]
    stain.refresh_from_db()
    assert stain.revision == 1


def test_a_refused_change_writes_no_revision(keeper, stain):
    assert "kind" in message_dict(lambda: edit(keeper, stain, kind="nonsense"))
    assert "name" in message_dict(lambda: edit(keeper, stain, name="  "))
    assert "needs_control" in message_dict(lambda: edit(keeper, stain, needs_control="yes"))
    assert "note" in message_dict(lambda: edit(keeper, stain, note=5))
    with pytest.raises(ValidationError, match=services.CHANGED[Stain]):
        services.update_stain(
            actor=keeper, stain_id=stain.pk, expected_revision=99, reason="x", name="Stale"
        )
    assert sequences(stain) == [1]


def test_the_text_is_stripped_before_it_is_frozen(keeper):
    created = services.create_stain(
        actor=keeper, code="SP", name="  Spaced  ", kind="other", note="  a note \n"
    )
    data = created.revisions.get().data["stain"]
    assert data["name"] == "Spaced" and data["note"] == "a note"


def test_earlier_revisions_keep_their_data_after_later_changes(keeper, stain):
    first = stain.revisions.get(sequence=1)
    snapshot = json.loads(json.dumps(first.data))
    edit(keeper, stain, reason="Rename", name="Renamed")
    edit(keeper, stain, reason="Retype", kind="ihc")
    edit(keeper, stain, reason="Note", note="Changed note")
    first.refresh_from_db()
    assert first.data == snapshot and first.data_sha256 == independent_sha(snapshot)
    assert stain.revisions.get(sequence=2).data["stain"]["name"] == "Renamed"
    assert stain.revisions.get(sequence=2).data["stain"]["kind"] == "special"
    assert stain.revisions.get(sequence=3).data["stain"]["note"] == "Fungi"
    for revision in stain.revisions.all():
        assert revision.data["stain"]["id"] == stain.pk
        assert revision.data["stain"]["code"] == "GMS"


def test_the_content_never_carries_the_default_or_status_marks(stain):
    assert set(revisions.content(stain)["stain"]) == {
        "id",
        "code",
        "name",
        "kind",
        "needs_control",
        "note",
    }


# 2. Database rules


@pytest.fixture
def seeded(stains):
    return stains["pas"]


def insert(stain, *, sequence, data=None, sha=None, actor=None):
    """Insert a revision through the ORM, as application code could."""
    data = data if data is not None else revisions.content(stain)
    return StainRevision.objects.create(
        stain=stain,
        sequence=sequence,
        data=data,
        data_sha256=sha or revisions.checksum(data),
        created_by=actor or User.objects.get(username="seeder"),
    )


def test_a_valid_next_revision_can_be_inserted(seeded):
    assert insert(seeded, sequence=2).sequence == 2


def test_a_revision_cannot_be_updated(seeded):
    revision = seeded.revisions.get()
    with pytest.raises(IntegrityError, match="never changes"), transaction.atomic():
        StainRevision.objects.filter(pk=revision.pk).update(reason="Rewritten")
    with pytest.raises(IntegrityError, match="never changes"), transaction.atomic():
        StainRevision.objects.filter(pk=revision.pk).update(data={"format": "x"})
    with pytest.raises(IntegrityError, match="never changes"), transaction.atomic():
        revision.reason = "Rewritten"
        revision.save()
    with pytest.raises(IntegrityError, match="never changes"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE catalog_stainrevision SET data_sha256 = %s WHERE id = %s",
                ["0" * 64, revision.pk],
            )
    revision.refresh_from_db()
    assert revision.reason == "Seeded"


def test_a_revision_cannot_be_deleted(seeded):
    revision = seeded.revisions.get()
    with pytest.raises(IntegrityError, match="never changes"), transaction.atomic():
        StainRevision.objects.filter(pk=revision.pk).delete()
    with pytest.raises(IntegrityError, match="never changes"), transaction.atomic():
        StainRevision.objects.all().delete()
    with pytest.raises(IntegrityError, match="never changes"), transaction.atomic():
        revision.delete()
    with pytest.raises(IntegrityError, match="never changes"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM catalog_stainrevision")
    assert StainRevision.objects.filter(pk=revision.pk).exists()


@pytest.mark.parametrize("sequence", [3, 5, 100])
def test_a_revision_that_skips_a_number_is_refused(seeded, sequence):
    with pytest.raises(IntegrityError, match="next number"), transaction.atomic():
        insert(seeded, sequence=sequence)
    assert sequences(seeded) == [1]


@pytest.mark.parametrize("sequence", [1, 0])
def test_a_revision_that_repeats_or_restarts_a_number_is_refused(seeded, sequence):
    with pytest.raises(IntegrityError), transaction.atomic():
        insert(seeded, sequence=sequence)
    assert sequences(seeded) == [1]


def test_the_first_revision_of_a_stain_must_be_number_one(db, make_user):
    creator = make_user("seeder")
    bare = Stain.objects.create(code="BARE", name="Bare", kind="other")
    with pytest.raises(IntegrityError, match="next number"), transaction.atomic():
        insert(bare, sequence=2, actor=creator)
    assert insert(bare, sequence=1, actor=creator).sequence == 1


def test_the_numbers_of_two_stains_are_counted_apart(stains):
    assert insert(stains["he"], sequence=2).sequence == 2
    assert insert(stains["pas"], sequence=2).sequence == 2
    with pytest.raises(IntegrityError, match="next number"), transaction.atomic():
        insert(stains["ck7"], sequence=3)


def test_a_revision_naming_another_stains_id_is_refused(stains):
    pas, he = stains["pas"], stains["he"]
    data = revisions.content(he)  # PAS revision holding HE's id and code
    with pytest.raises(IntegrityError, match="own stain"), transaction.atomic():
        insert(pas, sequence=2, data=data)
    only_id = revisions.content(pas)
    only_id["stain"]["id"] = he.pk
    with pytest.raises(IntegrityError, match="own stain"), transaction.atomic():
        insert(pas, sequence=2, data=only_id)
    assert sequences(pas) == [1]


def test_a_revision_with_a_wrong_code_is_refused(seeded):
    data = revisions.content(seeded)
    data["stain"]["code"] = "WRONG"
    with pytest.raises(IntegrityError, match="own stain"), transaction.atomic():
        insert(seeded, sequence=2, data=data)
    lower = revisions.content(seeded)
    lower["stain"]["code"] = seeded.code.lower()
    with pytest.raises(IntegrityError, match="own stain"), transaction.atomic():
        insert(seeded, sequence=2, data=lower)
    assert sequences(seeded) == [1]


def test_a_revision_without_the_stain_id_or_code_is_refused(seeded):
    for data in ({}, {"format": "pl.stain-revision/1"}, {"stain": {"id": seeded.pk}}):
        with pytest.raises(IntegrityError, match="own stain"), transaction.atomic():
            insert(seeded, sequence=2, data=data)


@pytest.mark.parametrize("sha", ["", "abc", "A" * 64, "g" * 64, "0" * 63, "0" * 65])
def test_the_checksum_must_be_64_lowercase_hex_digits(seeded, sha):
    # The sequence and the data are right, so only the checksum can be refused.
    with pytest.raises(DatabaseError), transaction.atomic():
        StainRevision.objects.create(
            stain=seeded,
            sequence=2,
            data=revisions.content(seeded),
            data_sha256=sha,
            created_by=User.objects.get(username="seeder"),
        )
    assert sequences(seeded) == [1]


def test_an_uppercase_checksum_is_refused(seeded):
    # The insert rule compares it with the content's checksum before the format check runs.
    sha = revisions.checksum(revisions.content(seeded)).upper()
    with pytest.raises(IntegrityError, match="checksum"), transaction.atomic():
        insert(seeded, sequence=2, sha=sha)


def test_the_stain_code_and_id_cannot_change(seeded):
    with pytest.raises(IntegrityError, match="code never changes"), transaction.atomic():
        Stain.objects.filter(pk=seeded.pk).update(code="OTHER")
    with pytest.raises(IntegrityError, match="code never changes"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("UPDATE catalog_stain SET code = 'OTHER' WHERE id = %s", [seeded.pk])
    with pytest.raises(IntegrityError), transaction.atomic():
        Stain.objects.filter(pk=seeded.pk).update(code=seeded.code.lower())
    seeded.code = "SAVED"
    with pytest.raises(IntegrityError), transaction.atomic():
        seeded.save()
    with pytest.raises(IntegrityError, match="id of a"), transaction.atomic():
        Stain.objects.filter(pk=seeded.pk).update(id=seeded.pk + 1000)
    with pytest.raises(IntegrityError), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("UPDATE catalog_stain SET id = id + 1000 WHERE id = %s", [seeded.pk])
    assert Stain.objects.get(pk=seeded.pk).code == "PAS"


def test_other_stain_columns_still_change_and_the_same_code_may_be_written_again(seeded):
    # A change of name or note commits only with its revision (test_stain_review_fixes).
    assert Stain.objects.filter(pk=seeded.pk).update(is_active=False, revision=7) == 1
    assert Stain.objects.filter(pk=seeded.pk).update(code=seeded.code) == 1


def test_a_stain_cannot_be_deleted(stains):
    pas = stains["pas"]
    with pytest.raises(IntegrityError, match="retired, never deleted"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM catalog_stain WHERE id = %s", [pas.pk])
    with pytest.raises(IntegrityError, match="retired, never deleted"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM catalog_stain")
    assert Stain.objects.filter(pk=pas.pk).exists()


def test_a_stain_without_revisions_cannot_be_deleted_by_the_orm_either(db):
    bare = Stain.objects.create(code="BARE", name="Bare", kind="other")
    with pytest.raises(IntegrityError, match="retired, never deleted"), transaction.atomic():
        Stain.objects.filter(pk=bare.pk).delete()
    with pytest.raises(IntegrityError), transaction.atomic():
        bare.delete()
    assert Stain.objects.filter(pk=bare.pk).exists()


def test_a_stain_with_revisions_cannot_be_deleted_by_the_orm_either(seeded):
    with pytest.raises(Exception) as caught, transaction.atomic():
        seeded.delete()
    assert isinstance(caught.value, IntegrityError) or "protected" in str(caught.value).lower()
    assert Stain.objects.filter(pk=seeded.pk).exists()
    assert seeded.revisions.count() == 1


def test_the_stain_check_constraints_hold_in_the_database(db):
    for values in (
        {"code": "lower", "name": "A", "kind": "other"},
        {"code": "BADKIND", "name": "B", "kind": "nonsense"},
        {
            "code": "INACTIVEDEF",
            "name": "C",
            "kind": "other",
            "is_default": True,
            "is_active": False,
        },
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Stain.objects.create(**values)
    assert not Stain.objects.exists()


# The reverse guards of 0004 and 0005


def reverse_sql(module):
    return importlib.import_module(f"catalog.migrations.{module}").REFUSE_WHILE_KEPT


def run(sql):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(sql)


GUARDS = ["0004_stain_catalog", "0005_stain_catalog_rules"]


@pytest.mark.parametrize("module", GUARDS)
def test_the_stain_reverse_guards_pass_on_an_empty_database(module):
    run(reverse_sql(module))


@pytest.mark.parametrize("module", GUARDS)
def test_the_stain_reverse_guards_refuse_while_a_stain_exists(module, stains):
    with pytest.raises(DatabaseError, match="stays applied"):
        run(reverse_sql(module))


@pytest.mark.parametrize("module", GUARDS)
def test_the_stain_reverse_guards_refuse_while_a_stain_exists_without_revisions(module, db):
    Stain.objects.create(code="BARE", name="Bare", kind="other")
    with pytest.raises(DatabaseError, match="stays applied"):
        run(reverse_sql(module))


@pytest.mark.parametrize("module", GUARDS)
def test_the_stain_reverse_guards_refuse_while_only_the_history_of_a_stain_exists(
    module, stains, keeper
):
    record_event(actor=keeper, action="stain.created", obj=stains["pas"], after={}, reason="")
    with connection.cursor() as cursor:  # TRUNCATE fires no trigger: the rows go, the event stays
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")  # TRUNCATE refuses pending FK checks
        # CASCADE: also the tables that reference these (slides name a stain revision), as the
        # database's foreign keys name them, so a later app's table never breaks this test.
        cursor.execute("TRUNCATE catalog_stainrevision, catalog_stain CASCADE")
    assert not Stain.objects.exists() and not StainRevision.objects.exists()
    with pytest.raises(DatabaseError, match="stays applied"):
        run(reverse_sql(module))


# 3. Selectors


def names(queryset):
    return [stain.name for stain in queryset]


def test_offered_stains_are_the_active_ones_by_name(keeper, stains):
    assert names(selectors.offered_stains()) == [
        "Cytokeratin 7",
        "Hematoxylin and eosin",
        "Periodic acid-Schiff",
    ]
    edit(keeper, stains["pas"], reason="Retire", is_active=False)
    assert names(selectors.offered_stains()) == ["Cytokeratin 7", "Hematoxylin and eosin"]


def test_offered_stains_keeps_the_current_one_when_it_is_retired(keeper, stains):
    pas = edit(keeper, stains["pas"], reason="Retire", is_active=False)
    for current in (pas, pas.pk):
        assert "Periodic acid-Schiff" in names(selectors.offered_stains(current))
    assert names(selectors.offered_stains(stains["ck7"])) == [
        "Cytokeratin 7",
        "Hematoxylin and eosin",
    ]
    assert names(selectors.offered_stains(pas)) == [
        "Cytokeratin 7",
        "Hematoxylin and eosin",
        "Periodic acid-Schiff",
    ]


def test_offered_stains_filters_by_kind_and_still_keeps_a_current_one_of_that_kind(keeper, stains):
    assert names(selectors.offered_stains(kind="ihc")) == ["Cytokeratin 7"]
    assert names(selectors.offered_stains(kind="routine")) == ["Hematoxylin and eosin"]
    assert names(selectors.offered_stains(kind="ish")) == []
    pas = edit(keeper, stains["pas"], reason="Retire", is_active=False)
    assert names(selectors.offered_stains(kind="special")) == []
    assert names(selectors.offered_stains(pas, kind="special")) == ["Periodic acid-Schiff"]
    assert names(selectors.offered_stains(pas, kind="ihc")) == ["Cytokeratin 7"]


def test_offered_stains_orders_equal_names_by_id(keeper):
    first = services.create_stain(actor=keeper, code="A1", name="Same", kind="other")
    edit(keeper, first, reason="Retire", is_active=False)
    second = services.create_stain(actor=keeper, code="A2", name="Same", kind="other")
    found = selectors.offered_stains(first)
    assert [stain.pk for stain in found] == [first.pk, second.pk]


def test_default_stain_is_the_marked_one_or_none(keeper, stains):
    assert selectors.default_stain() == stains["he"]
    edit(keeper, stains["ck7"], reason="Move", is_default=True)
    assert selectors.default_stain() == stains["ck7"]
    Stain.objects.update(is_default=False)
    assert selectors.default_stain() is None


def test_current_revision_is_the_newest(keeper, stain):
    assert selectors.current_revision(stain).sequence == 1
    edit(keeper, stain, reason="Two", name="Two")
    edit(keeper, stain, reason="Three", note="Three")
    newest = selectors.current_revision(stain)
    assert newest.sequence == 3 and newest.data["stain"]["note"] == "Three"
    assert selectors.current_revision(stain.pk) == newest
    edit(keeper, stain, reason="Retire", is_active=False)
    assert selectors.current_revision(stain) == newest


def test_current_revision_is_none_for_a_stain_without_revisions(db):
    bare = Stain.objects.create(code="BARE", name="Bare", kind="other")
    assert selectors.current_revision(bare) is None


def test_stain_as_frozen_reads_the_revision_not_the_stain(keeper, stain):
    first = selectors.current_revision(stain)
    edit(keeper, stain, reason="Change", name="Renamed", kind="ihc", needs_control=False, note="")
    frozen = selectors.stain_as_frozen(first)
    assert frozen == revisions.FrozenStain(
        stain_id=stain.pk,
        sequence=1,
        code="GMS",
        name="Grocott methenamine silver",
        kind="special",
        kind_label="Special stain",
        needs_control=True,
        note="Fungi",
    )
    newest = selectors.stain_as_frozen(selectors.current_revision(stain))
    assert (newest.sequence, newest.name, newest.kind, newest.kind_label) == (
        2,
        "Renamed",
        "ihc",
        "Immunohistochemistry",
    )
    assert newest.needs_control is False and newest.note == ""


@pytest.mark.parametrize(
    "kind, label",
    [
        ("routine", "Routine"),
        ("special", "Special stain"),
        ("ihc", "Immunohistochemistry"),
        ("ish", "In situ hybridization"),
        ("other", "Other procedure"),
    ],
)
def test_the_kind_label_of_every_kind(keeper, kind, label):
    created = services.create_stain(actor=keeper, code="K", name="Kind test", kind=kind)
    assert selectors.stain_as_frozen(selectors.current_revision(created)).kind_label == label


def test_a_kind_this_version_does_not_know_is_shown_as_stored(seeded):
    revision = seeded.revisions.get()
    revision.data = {**revision.data, "stain": {**revision.data["stain"], "kind": "future"}}
    shown = revisions.frozen(revision)  # not saved: revisions are append-only
    assert shown.kind == "future" and shown.kind_label == "future"


# 4. Views


def statuses(content):
    """The status labels shown in a page's body (not the help text that names them)."""
    return re.findall(r"\n(Current revision|Earlier revision|Current)</span>", content)


def frozen_panel(content):
    """The panel of the frozen values, without the help text that names every kind."""
    return content.split("As saved in this revision")[1].split("revision-heading")[0]


def revision_url(stain, sequence):
    return reverse("catalog:stain-revision", args=[stain.pk, sequence])


def detail_url(stain):
    return reverse("catalog:stain-detail", args=[stain.pk])


def test_the_list_filters_by_kind(client, keeper, stains):
    client.force_login(keeper)
    url = reverse("catalog:stain-list")
    found = client.get(url, {"kind": "ihc"}).content
    assert b"Cytokeratin 7" in found
    assert b"Hematoxylin and eosin" not in found and b"Periodic acid-Schiff" not in found
    both = client.get(url).content
    for name in (b"Cytokeratin 7", b"Hematoxylin and eosin", b"Periodic acid-Schiff"):
        assert name in both


def test_the_list_filters_by_status_and_kind_together(client, keeper, stains):
    edit(keeper, stains["pas"], reason="Retire", is_active=False)
    client.force_login(keeper)
    url = reverse("catalog:stain-list")
    retired = client.get(url, {"active": "no"}).content
    assert b"Periodic acid-Schiff" in retired and b"Cytokeratin 7" not in retired
    active = client.get(url, {"active": "yes"}).content
    assert b"Periodic acid-Schiff" not in active and b"Cytokeratin 7" in active
    assert b"Periodic acid-Schiff" in client.get(url, {"active": "all", "kind": "special"}).content
    assert (
        b"Periodic acid-Schiff" not in client.get(url, {"active": "yes", "kind": "special"}).content
    )


def test_the_list_searches_by_name_and_by_code(client, keeper, stains):
    client.force_login(keeper)
    url = reverse("catalog:stain-list")
    by_name = client.get(url, {"q": "cytokeratin"}).content
    assert b"Cytokeratin 7" in by_name and b"Periodic acid-Schiff" not in by_name
    by_code = client.get(url, {"q": "pas"}).content
    assert b"Periodic acid-Schiff" in by_code and b"Cytokeratin 7" not in by_code
    assert b"Hematoxylin" not in client.get(url, {"q": "CK7"}).content
    assert b"Cytokeratin 7" in client.get(url, {"q": "ck7"}).content


def test_the_list_marks_the_default_and_the_control_slide(client, keeper, stains):
    client.force_login(keeper)
    page = client.get(reverse("catalog:stain-list"))
    assert b"Default" in page.content and b"Needed" in page.content


def test_the_list_keeps_its_query_budget_with_more_rows_than_one_page(client, keeper, stains):
    client.force_login(keeper)
    url = reverse("catalog:stain-list")

    def bulk(start, count):
        Stain.objects.bulk_create(
            Stain(code=f"BULK{n}", name=f"Bulk stain {n:03d}", kind="special")
            for n in range(start, start + count)
        )

    bulk(0, 3)
    with CaptureQueriesContext(connection) as few:
        assert client.get(url).status_code == 200
    bulk(10, 120)
    with CaptureQueriesContext(connection) as many:
        assert client.get(url).status_code == 200
    assert Stain.objects.count() > 100
    assert len(many) <= len(few) + 1, (len(few), len(many))
    assert len(many) <= 25


def test_the_record_page_lists_the_revisions_newest_first_with_links(client, keeper, stain):
    edit(keeper, stain, reason="Second change", name="Second name")
    edit(keeper, stain, reason="Third change", note="Third note")
    client.force_login(keeper)
    content = client.get(detail_url(stain)).content.decode()
    links = [revision_url(stain, n) for n in (3, 2, 1)]
    positions = [content.index(f'href="{link}"') for link in links]
    assert positions == sorted(positions)
    assert statuses(content) == ["Current"]
    assert content.index("Third change") < content.index("Second change")
    assert "Added for the fungal work-up" in content
    assert "keeper" in content


def test_the_record_page_marks_only_the_newest_revision_current(client, keeper, stain):
    client.force_login(keeper)
    one = client.get(detail_url(stain)).content.decode()
    assert statuses(one) == ["Current"]
    edit(keeper, stain, reason="Second", name="Second name")
    two = client.get(detail_url(stain)).content.decode()
    assert statuses(two) == ["Current"]
    start = two.index(f'href="{revision_url(stain, 2)}"')
    end = two.index(f'href="{revision_url(stain, 1)}"')
    assert statuses(two[start:end]) == ["Current"]
    assert statuses(two[end:]) == []


def test_the_record_page_of_a_retired_stain_still_lists_its_revisions(client, keeper, stain):
    edit(keeper, stain, reason="Retire", is_active=False)
    client.force_login(keeper)
    page = client.get(detail_url(stain)).content.decode()
    assert "This stain is retired." in page and revision_url(stain, 1) in page


@pytest.mark.parametrize("role", [*KEEPERS, *READ_ONLY])
def test_every_staff_role_reads_a_revision(client, make_user, stain, role):
    client.force_login(make_user(f"u-{role}", role))
    response = client.get(revision_url(stain, 1))
    assert response.status_code == 200
    assert stain.revisions.get().data_sha256.encode() in response.content


def test_a_revision_page_shows_the_frozen_values_and_the_checksum(client, keeper, stain):
    client.force_login(keeper)
    revision = stain.revisions.get()
    content = client.get(revision_url(stain, 1)).content.decode()
    for shown in (
        "GMS",
        "Grocott methenamine silver",
        "Special stain",
        "Fungi",
        "Added for the fungal work-up",
        revision.data_sha256,
    ):
        assert shown in content, shown
    assert statuses(content) == ["Current revision"]


def test_a_revision_page_shows_what_the_stain_was_not_what_it_is_now(client, keeper, stain):
    edit(keeper, stain, reason="Rework", name="Silver stain", kind="ihc", note="Replaced note")
    client.force_login(keeper)
    first = client.get(revision_url(stain, 1))
    frozen = first.context["frozen"]
    assert (frozen.name, frozen.kind, frozen.note) == (
        "Grocott methenamine silver",
        "special",
        "Fungi",
    )
    panel = frozen_panel(first.content.decode())
    assert "Grocott methenamine silver" in panel and "Special stain" in panel
    assert "Fungi" in panel
    assert "Replaced note" not in panel and "Immunohistochemistry" not in panel
    assert "Silver stain" not in panel
    second = frozen_panel(client.get(revision_url(stain, 2)).content.decode())
    assert "Replaced note" in second and "Immunohistochemistry" in second
    assert "Silver stain" in second and "Fungi" not in second


def test_an_earlier_revision_says_so_and_the_newest_does_not(client, keeper, stain):
    edit(keeper, stain, reason="Rename", name="Renamed")
    client.force_login(keeper)
    notice = "The stain has changed since this revision."
    old = client.get(revision_url(stain, 1)).content.decode()
    assert "Earlier revision" in statuses(old) and "Current revision" not in statuses(old)
    new = client.get(revision_url(stain, 2)).content.decode()
    assert statuses(new) == ["Current revision"]
    # The help panel quotes the notice on every revision page; only an earlier one shows it too.
    assert old.count(notice) == new.count(notice) + 1


def test_a_revision_page_shows_who_saved_it_and_why(client, keeper, stain):
    client.force_login(keeper)
    content = client.get(revision_url(stain, 1)).content.decode()
    assert "keeper" in content and "Added for the fungal work-up" in content


@pytest.mark.parametrize("sequence", [0, 2, 99])
def test_a_revision_that_does_not_exist_is_not_found(client, keeper, stain, sequence):
    client.force_login(keeper)
    assert client.get(revision_url(stain, sequence)).status_code == 404


def test_a_stain_that_does_not_exist_has_no_revision_page(client, keeper, stain):
    client.force_login(keeper)
    assert (
        client.get(reverse("catalog:stain-revision", args=[stain.pk + 1000, 1])).status_code == 404
    )


def test_a_revision_of_another_stain_is_not_served_under_the_wrong_stain(client, keeper, stains):
    edit(keeper, stains["pas"], reason="Rename", name="PAS renamed")  # PAS now has revision 2
    client.force_login(keeper)
    assert client.get(revision_url(stains["pas"], 2)).status_code == 200
    assert client.get(revision_url(stains["ck7"], 2)).status_code == 404
    first = client.get(revision_url(stains["ck7"], 1))
    assert first.status_code == 200 and b"Cytokeratin 7" in first.content
    assert b"PAS renamed" not in first.content


def test_portal_accounts_and_visitors_cannot_read_a_revision(client, portal_user, stain):
    assert client.get(revision_url(stain, 1)).status_code == 302
    client.force_login(portal_user)
    assert client.get(revision_url(stain, 1)).status_code == 403


@pytest.mark.parametrize("role", READ_ONLY)
def test_read_only_roles_cannot_open_or_post_the_stain_forms(client, make_user, stains, role):
    pas = stains["pas"]
    client.force_login(make_user(f"ro-{role}", role))
    create, edit_url = reverse("catalog:stain-create"), reverse("catalog:stain-edit", args=[pas.pk])
    assert client.get(create).status_code == 403
    assert client.get(edit_url).status_code == 403
    posted = {
        "name": "Nope",
        "code": "nope",
        "kind": "ihc",
        "expected_revision": "1",
        "is_active": "on",
        "reason": "x",
    }
    assert client.post(create, posted).status_code == 403
    assert client.post(edit_url, posted).status_code == 403
    assert Stain.objects.count() == 3 and sequences(pas) == [1]


@pytest.mark.parametrize("role", KEEPERS)
def test_keepers_create_and_edit_a_stain_through_the_forms(client, make_user, stains, role):
    client.force_login(make_user(f"k-{role}", role))
    response = client.post(
        reverse("catalog:stain-create"),
        {
            "name": "Masson trichrome",
            "code": "mt",
            "kind": "special",
            "needs_control": "on",
            "note": "Collagen",
            "reason": "Added",
        },
    )
    assert response.status_code == 302
    created = Stain.objects.get(code="MT")
    assert sequences(created) == [1] and created.needs_control
    response = client.post(
        reverse("catalog:stain-edit", args=[created.pk]),
        {
            "name": "Masson's trichrome",
            "kind": "special",
            "needs_control": "on",
            "note": "Collagen",
            "is_active": "on",
            "expected_revision": "1",
            "reason": "Apostrophe",
        },
    )
    assert response.status_code == 302
    assert sequences(created) == [1, 2]
    assert created.revisions.get(sequence=2).reason == "Apostrophe"


def test_editing_through_the_form_only_retires_without_a_new_revision(client, keeper, stains):
    pas = stains["pas"]
    client.force_login(keeper)
    response = client.post(
        reverse("catalog:stain-edit", args=[pas.pk]),
        {
            "name": pas.name,
            "kind": pas.kind,
            "needs_control": "on",
            "note": "",
            "expected_revision": "1",
            "reason": "Retired",
        },
    )
    assert response.status_code == 302
    pas.refresh_from_db()
    assert pas.is_active is False and sequences(pas) == [1]


def test_a_stale_edit_form_shows_the_changed_message_and_keeps_typing(client, keeper, stain):
    drawn = {
        "name": "Typed on the old page",
        "kind": "special",
        "needs_control": "on",
        "note": "Fungi",
        "is_active": "on",
        "expected_revision": str(stain.revision),
        "reason": "Typed",
    }
    edit(keeper, stain, reason="Changed meanwhile", note="Meanwhile")
    client.force_login(keeper)
    response = client.post(reverse("catalog:stain-edit", args=[stain.pk]), drawn)
    assert response.status_code == 200
    assert services.CHANGED[Stain].encode() in response.content
    assert b"Typed on the old page" in response.content
    stain.refresh_from_db()
    assert stain.name == "Grocott methenamine silver" and stain.revision == 2
    assert sequences(stain) == [1, 2]


def test_a_stale_edit_form_with_its_own_errors_still_says_the_stain_changed(client, keeper, stain):
    drawn = {"name": "", "kind": "special", "expected_revision": "1", "reason": ""}
    edit(keeper, stain, reason="Changed meanwhile", note="Meanwhile")
    client.force_login(keeper)
    response = client.post(reverse("catalog:stain-edit", args=[stain.pk]), drawn)
    assert response.status_code == 200
    assert services.CHANGED[Stain].encode() in response.content


def test_the_edit_form_refuses_an_unchanged_save_inline(client, keeper, stain):
    client.force_login(keeper)
    response = client.post(
        reverse("catalog:stain-edit", args=[stain.pk]),
        {
            "name": stain.name,
            "kind": stain.kind,
            "needs_control": "on",
            "note": stain.note,
            "is_active": "on",
            "expected_revision": "1",
            "reason": "Nothing",
        },
    )
    assert response.status_code == 200
    assert b"Change at least one detail before saving." in response.content
    assert sequences(stain) == [1]


def test_the_create_form_refuses_a_kind_outside_the_list_inline(client, keeper):
    client.force_login(keeper)
    response = client.post(
        reverse("catalog:stain-create"), {"name": "Odd", "code": "odd", "kind": "nonsense"}
    )
    assert response.status_code == 200 and response.context["form"].errors["kind"]
    assert not Stain.objects.exists()


# 5. Two supervisors editing the same stain at once


@pytest.mark.django_db(transaction=True)
def test_two_edits_of_one_stain_with_the_same_revision_save_one_and_refuse_one(make_user):
    actor_a, actor_b = make_user("racer-a", "supervisor"), make_user("racer-b", "supervisor")
    created = services.create_stain(actor=actor_a, code="RACE", name="Race", kind="other", note="")
    barrier = threading.Barrier(2)
    outcomes = {}

    def run(actor, note):
        try:
            barrier.wait(timeout=10)
            services.update_stain(
                actor=User.objects.get(pk=actor.pk),
                stain_id=created.pk,
                expected_revision=1,
                reason=f"Note by {actor.username}",
                note=note,
            )
            outcomes[actor.username] = "saved"
        except ValidationError as error:
            outcomes[actor.username] = error.messages
        except Exception as error:  # a deadlock or an IntegrityError is the failure under test
            outcomes[actor.username] = repr(error)
        finally:
            connections.close_all()

    threads = [
        threading.Thread(target=run, args=(actor_a, "Note from A")),
        threading.Thread(target=run, args=(actor_b, "Note from B")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert len(outcomes) == 2, outcomes
    saved = [name for name, outcome in outcomes.items() if outcome == "saved"]
    refused = [outcome for outcome in outcomes.values() if outcome != "saved"]
    assert len(saved) == 1, outcomes
    assert refused == [[services.CHANGED[Stain]]], outcomes
    stain = Stain.objects.get(pk=created.pk)
    assert stain.revision == 2
    assert stain.note == f"Note from {saved[0][-1].upper()}"
    assert sequences(stain) == [1, 2]
    revision = stain.revisions.get(sequence=2)
    assert revision.data["stain"]["note"] == stain.note
    assert revision.reason == f"Note by {saved[0]}"
    assert revision.data_sha256 == independent_sha(revision.data)


def test_a_note_longer_than_2000_characters_is_refused(keeper):
    from catalog.services import create_stain

    with pytest.raises(ValidationError) as raised:
        create_stain(actor=keeper, code="LONG", name="Long note", kind="special", note="x" * 2001)
    assert "note" in raised.value.message_dict
    assert (
        create_stain(
            actor=keeper, code="FULL", name="Full note", kind="special", note="x" * 2000
        ).note
        == "x" * 2000
    )
