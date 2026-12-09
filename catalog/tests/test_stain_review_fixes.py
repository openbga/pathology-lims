"""Fixes of the independent review of the stain catalog (S1 to S4), with the neighbouring cases:
the lock order of a mark move against a caller holding several records of the list, what the
database checks of a stain revision and of a change of what a stain is, the demonstration seed
against a default the laboratory marked itself, and a null character given to the services.
Synthetic data only."""

import json
import threading
import time

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.test.utils import CaptureQueriesContext

from accounts.models import User
from catalog import revisions, selectors, services
from catalog.models import Stain, StainRevision
from jobs.locks import share_lock

from .kinds import ALL, IDS, PRIORITY, SEX_VALUE, STAIN

pytestmark = pytest.mark.django_db
THREADED = pytest.mark.django_db(transaction=True)
SHARED = "synthetic-test-password-only"


# S1: moving a mark locks the list's rows in ascending id, as a caller holding several does.


def _pid():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def _waiting(pid):
    with connections["default"].cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_locks WHERE pid = %s AND NOT granted", [pid])
        return cursor.fetchone()[0] > 0


def _until(condition, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def _share(model, *ids):
    """Hold rows FOR SHARE as a later caller does: of one list, in ascending id."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT id FROM {model._meta.db_table} WHERE id = ANY(%s) ORDER BY id FOR SHARE",
            [list(ids)],
        )
        return [row[0] for row in cursor.fetchall()]


MARKS = [
    pytest.param(PRIORITY, "is_default", id="priority"),
    pytest.param(SEX_VALUE, "means_unknown", id="sex_value"),
    pytest.param(STAIN, "is_default", id="stain"),
]


@THREADED
@pytest.mark.parametrize("kind, mark", MARKS)
@pytest.mark.parametrize("holder_is", ["lower", "higher"])
def test_moving_the_mark_waits_for_a_caller_holding_both_rows_in_id_order(
    kind, mark, holder_is, make_user
):
    """The caller holds the lower row, the mark move starts and waits, then the caller takes the
    higher row: no deadlock, whichever of the two holds the mark."""
    keeper = make_user("mover", "supervisor")
    first = kind.make(keeper, code="FIRST", name="First", **{mark: holder_is == "lower"})
    second = kind.make(keeper, code="SECOND", name="Second", **{mark: holder_is == "higher"})
    assert first.pk < second.pk
    holder, target = (first, second) if holder_is == "lower" else (second, first)
    lower, higher = first, second
    took_lower, go = threading.Event(), threading.Event()
    pids, results = {}, {}

    def caller():
        try:
            pids["caller"] = _pid()
            with transaction.atomic():
                _share(kind.model, lower.pk)
                took_lower.set()
                go.wait(60)
                _share(kind.model, higher.pk)
            results["caller"] = "ok"
        except Exception as error:
            results["caller"] = getattr(error.__cause__, "sqlstate", None) or repr(error)
        finally:
            connections.close_all()

    def mover():
        try:
            pids["mover"] = _pid()
            kind.update(
                actor=User.objects.get(pk=keeper.pk),
                **{kind.id_kw: target.pk},
                expected_revision=1,
                reason="Mark moved",
                **{mark: True},
            )
            results["mover"] = "ok"
        except Exception as error:
            results["mover"] = getattr(error.__cause__, "sqlstate", None) or repr(error)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=caller)]
    threads[0].start()
    assert took_lower.wait(30)
    threads.append(threading.Thread(target=mover))
    threads[1].start()
    assert _until(lambda: "mover" in pids and _waiting(pids["mover"]))
    go.set()
    for thread in threads:
        thread.join(60)
    assert results == {"caller": "ok", "mover": "ok"}, results
    assert list(kind.model.objects.filter(**{mark: True})) == [kind.model.objects.get(pk=target.pk)]
    assert not getattr(kind.model.objects.get(pk=holder.pk), mark)


@THREADED
def test_moving_the_default_stain_waits_for_an_order_holding_three_stains(make_user):
    """The caller holds three stains in one statement (the next item's order of several stains)
    while the default moves from the lowest to the highest."""
    keeper = make_user("mover", "supervisor")
    made = [
        STAIN.make(keeper, code=code, name=code.title(), is_default=code == "HE")
        for code in ("HE", "PAS", "GMS")
    ]
    held, go = threading.Event(), threading.Event()
    pids, results = {}, {}

    def caller():
        try:
            with transaction.atomic():
                # the helper the services docstring names, given the ids in any order
                assert share_lock(Stain, [s.pk for s in reversed(made)]) == [s.pk for s in made]
                held.set()
                go.wait(60)
            results["caller"] = "ok"
        except Exception as error:
            results["caller"] = repr(error)
        finally:
            connections.close_all()

    def mover():
        try:
            pids["mover"] = _pid()
            services.update_stain(
                actor=User.objects.get(pk=keeper.pk),
                stain_id=made[2].pk,
                expected_revision=1,
                reason="GMS default",
                is_default=True,
            )
            results["mover"] = "ok"
        except Exception as error:
            results["mover"] = repr(error)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=caller)]
    threads[0].start()
    assert held.wait(30)
    threads.append(threading.Thread(target=mover))
    threads[1].start()
    assert _until(lambda: "mover" in pids and _waiting(pids["mover"]))
    assert "mover" not in results  # it waits for the order, not around it
    go.set()
    for thread in threads:
        thread.join(60)
    assert results == {"caller": "ok", "mover": "ok"}, results
    assert selectors.default_stain().code == "GMS"


@pytest.mark.parametrize("kind, mark", MARKS)
def test_the_move_locks_the_record_and_the_holder_in_ascending_id(kind, mark, keeper):
    """The SQL the mark move sends locks both rows in one statement ordered by id, before it
    changes either."""
    holder = kind.make(keeper, code="FIRST", name="First", **{mark: True})
    target = kind.make(keeper, code="SECOND", name="Second")
    with CaptureQueriesContext(connection) as queries:
        kind.change(keeper, target, **{mark: True})
    table = kind.model._meta.db_table
    sqls = [q["sql"] for q in queries]
    locks = [i for i, sql in enumerate(sqls) if "FOR UPDATE" in sql and f'FROM "{table}"' in sql]
    writes = [i for i, sql in enumerate(sqls) if sql.startswith(f'UPDATE "{table}"')]
    first = sqls[locks[0]]
    assert f'ORDER BY "{table}"."id" ASC' in first
    assert f"IN ({target.pk}, {holder.pk})" in first or f"IN ({holder.pk}, {target.pk})" in first
    assert locks[0] < writes[0]


@pytest.mark.parametrize("kind, mark", MARKS)
def test_a_change_that_does_not_mark_locks_only_its_own_row(kind, mark, keeper):
    kind.make(keeper, code="FIRST", name="First", **{mark: True})
    target = kind.make(keeper, code="SECOND", name="Second")
    with CaptureQueriesContext(connection) as queries:
        kind.change(keeper, target, name="Renamed")
    table = kind.model._meta.db_table
    locks = [
        q["sql"] for q in queries if "FOR UPDATE" in q["sql"] and f'FROM "{table}"' in q["sql"]
    ]
    assert len(locks) == 1 and f"IN ({target.pk})" in locks[0]


# S2: the database checks what a revision holds, its checksum, and that a change of what a stain
# is commits with its revision.


def _insert(stain, sequence, data, sha=None):
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO catalog_stainrevision (stain_id, sequence, data, data_sha256, reason, "
            "created_at, created_by_id) VALUES (%s, %s, %s::jsonb, %s, '', now(), "
            "(SELECT created_by_id FROM catalog_stainrevision LIMIT 1))",
            [stain.pk, sequence, json.dumps(data), sha or revisions.checksum(data)],
        )


def _now_immediate(*statements):
    """Run each (sql, params), then check the deferred rules at once, as the commit would."""
    with transaction.atomic(), connection.cursor() as cursor:
        for sql, params in statements:
            cursor.execute(sql, list(params))
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


@pytest.mark.parametrize(
    "field, value",
    [
        ("name", "Not this stain"),
        ("kind", "ihc"),
        ("needs_control", False),
        ("note", "A note the stain never had"),
        ("id", "PK_AS_TEXT"),
    ],
)
def test_a_revision_whose_content_is_not_its_stains_is_refused(stains, field, value):
    pas = stains["pas"]
    forged = revisions.content(pas)
    forged["stain"][field] = str(pas.pk) if value == "PK_AS_TEXT" else value
    with pytest.raises(IntegrityError, match="own stain is"):
        _insert(pas, 2, forged)
    assert pas.revisions.count() == 1


@pytest.mark.parametrize(
    "change",
    ["no_format", "other_format", "extra_key", "extra_stain_key", "missing_note", "only_id_code"],
)
def test_a_revision_not_in_the_format_is_refused(stains, change):
    pas = stains["pas"]
    data = revisions.content(pas)
    if change == "no_format":
        del data["format"]
    elif change == "other_format":
        data["format"] = "pl.stain-revision/2"
    elif change == "extra_key":
        data["extra"] = 1
    elif change == "extra_stain_key":
        data["stain"]["extra"] = 1
    elif change == "missing_note":
        del data["stain"]["note"]
    else:
        data = {"stain": {"id": pas.pk, "code": pas.code}}
    with pytest.raises(IntegrityError, match="own stain is"):
        _insert(pas, 2, data)
    assert pas.revisions.count() == 1


@pytest.mark.parametrize("sha", ["0" * 64, "f" * 64, "UPPER"])
def test_a_checksum_that_is_not_the_contents_is_refused(stains, sha):
    pas = stains["pas"]
    data = revisions.content(pas)
    if sha == "UPPER":
        sha = revisions.checksum(data).upper()
    with pytest.raises(IntegrityError, match="checksum"):
        _insert(pas, 2, data, sha)
    assert pas.revisions.count() == 1


def test_the_revision_of_the_row_as_it_reads_is_accepted(stains):
    pas = stains["pas"]
    _insert(pas, 2, revisions.content(pas))
    assert selectors.stain_as_frozen(selectors.current_revision(pas)).sequence == 2


TRICKY = (
    'Ünïcödé — 免疫组化 🧪 \x7f tab\there\r\nquote" back\\slash </script> '
    "   \xa0nbsp \U0001f600 \x1f\x01 end"
)


@pytest.mark.parametrize("needs_control", [True, False])
def test_the_database_checksum_is_the_one_python_writes(keeper, needs_control):
    stain = services.create_stain(
        actor=keeper,
        code="TRICKY",
        name='Ünïcödé 免疫 🧪 "q" \\',
        kind="other",
        needs_control=needs_control,
        note=TRICKY,
        reason="Escapes",
    )
    revision = stain.revisions.get()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT catalog_stain_checksum(id, code, name, kind, needs_control, note) "
            "FROM catalog_stain WHERE id = %s",
            [stain.pk],
        )
        assert cursor.fetchone()[0] == revision.data_sha256 == revisions.checksum(revision.data)
    # and a second revision with every escape changed is accepted too
    services.update_stain(
        actor=keeper,
        stain_id=stain.pk,
        expected_revision=stain.revision,
        reason="Again",
        note=TRICKY[::-1].strip(),
    )
    assert stain.revisions.count() == 2


@pytest.mark.parametrize(
    "assignment",
    [
        "name = 'Renamed outside'",
        "kind = 'ihc'",
        "needs_control = NOT needs_control",
        "note = 'Outside note'",
    ],
)
def test_a_change_of_what_the_stain_is_without_its_revision_is_refused_at_commit(
    stains, assignment
):
    pas = stains["pas"]
    with pytest.raises(IntegrityError, match="saved with its next revision"):
        _now_immediate((f"UPDATE catalog_stain SET {assignment} WHERE id = %s", [pas.pk]))
    assert Stain.objects.get(pk=pas.pk).name == "Periodic acid-Schiff"


def test_the_refusal_waits_for_the_commit_so_the_revision_may_follow_the_row(stains):
    pas = stains["pas"]
    with transaction.atomic():
        Stain.objects.filter(pk=pas.pk).update(name="Renamed with a revision")
        pas.refresh_from_db()
        _insert(pas, 2, revisions.content(pas))
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert selectors.stain_as_frozen(selectors.current_revision(pas)).name == pas.name


def test_a_change_undone_in_the_same_transaction_needs_no_revision(stains):
    pas = stains["pas"]
    _now_immediate(
        ("UPDATE catalog_stain SET name = 'Briefly' WHERE id = %s", [pas.pk]),
        ("UPDATE catalog_stain SET name = 'Periodic acid-Schiff' WHERE id = %s", [pas.pk]),
    )
    assert pas.revisions.count() == 1


def test_a_revision_written_before_the_row_changes_is_refused(stains):
    """The revision must hold the row as it reads when written, not as it will read."""
    pas = stains["pas"]
    renamed = revisions.content(pas)
    renamed["stain"]["name"] = "Renamed later"
    with pytest.raises(IntegrityError, match="own stain is"):
        _insert(pas, 2, renamed)


@pytest.mark.parametrize(
    "assignment",
    ["is_active = false", "revision = revision + 5", "is_default = false", "code = code"],
)
def test_other_columns_change_without_a_revision(stains, assignment):
    pas = stains["pas"]
    _now_immediate((f"UPDATE catalog_stain SET {assignment} WHERE id = %s", [pas.pk]))
    assert pas.revisions.count() == 1


def test_a_whole_row_save_that_changes_nothing_of_the_stain_needs_no_revision(stains):
    """Django's save writes every column: the rule looks at the values, not the columns."""
    pas = stains["pas"]
    with transaction.atomic():
        pas.revision += 1
        pas.save()
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert pas.revisions.count() == 1


def test_every_service_change_satisfies_the_rules_at_commit(keeper, stains):
    pas, he = stains["pas"], stains["he"]
    with transaction.atomic():
        for data in (
            {"name": "Renamed"},
            {"kind": "other", "needs_control": False},
            {"note": "Line one\nline two"},
            {"is_default": True},
            {"name": "Periodic acid-Schiff"},
        ):
            pas.refresh_from_db()
            services.update_stain(
                actor=keeper,
                stain_id=pas.pk,
                expected_revision=pas.revision,
                reason="Rules",
                **data,
            )
        he.refresh_from_db()
        services.update_stain(
            actor=keeper,
            stain_id=he.pk,
            expected_revision=he.revision,
            reason="Retire",
            is_active=False,
        )
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    assert list(pas.revisions.order_by("sequence").values_list("sequence", flat=True)) == [
        1,
        2,
        3,
        4,
        5,
    ]


def test_a_stain_without_revisions_is_still_retired_and_marked_freely(db):
    """The rule is about a change of what a stain is; a stain written without one (as a
    migration might) keeps its other columns changeable."""
    bare = Stain.objects.create(code="BARE", name="Bare", kind="other")
    _now_immediate(("UPDATE catalog_stain SET is_active = false WHERE id = %s", [bare.pk]))
    with pytest.raises(IntegrityError, match="saved with its next revision"):
        _now_immediate(("UPDATE catalog_stain SET name = 'Named' WHERE id = %s", [bare.pk]))


# S3: the seed leaves a default the laboratory marked itself.


@pytest.fixture
def seeded_demo(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    return User.objects.get(username="demo_supervisor")


def test_rerunning_the_seed_leaves_the_laboratorys_own_default_stain(seeded_demo):
    own = services.create_stain(
        actor=seeded_demo,
        code="ROUT",
        name="Our routine stain",
        kind="routine",
        is_default=True,
        reason="Our own default",
    )
    call_command("seed_demo", verbosity=0)
    assert selectors.default_stain() == own
    assert not Stain.objects.get(code="HE").is_default


def test_the_seed_adds_he_unmarked_when_the_laboratory_has_its_own_default(seeded_demo):
    """The review's case: a demonstration seeded before the stain catalog, upgraded; the
    laboratory marks a default of its own; the seed reruns. HE is added without the mark, and the
    laboratory's stain gets no event."""
    from core.models import AuditEvent

    with connection.cursor() as cursor:  # as before the catalog: TRUNCATE fires no trigger
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        # CASCADE: also the tables that reference these (the demonstration's slides), as the
        # database's foreign keys name them, so a later app's table never breaks this test.
        cursor.execute("TRUNCATE catalog_stainrevision, catalog_stain CASCADE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")  # back to how a transaction starts
    own = services.create_stain(
        actor=seeded_demo,
        code="ROUT",
        name="Our routine stain",
        kind="routine",
        is_default=True,
        reason="Our own default",
    )
    history = AuditEvent.objects.filter(object_type="catalog.stain", object_id=str(own.pk))
    events = history.count()
    call_command("seed_demo", verbosity=0)
    assert selectors.default_stain() == own
    assert not Stain.objects.get(code="HE").is_default
    assert Stain.objects.filter(is_default=True).count() == 1
    assert history.count() == events
    own.refresh_from_db()
    assert own.revision == 1


def test_the_seed_marks_he_when_no_stain_is_marked(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    call_command("seed_demo", verbosity=0)
    assert selectors.default_stain().code == "HE"


# S4: a null character given to the services is refused, not a database error.

TEXT_FIELDS = {
    "case_type": ("name", "kind", "prefix"),
    "procedure": ("name",),
    "fixative": ("name",),
    "priority": ("name",),
    "sex_value": ("name",),
    "stain": ("name", "kind", "note"),
}


def _nul_cases():
    for kind in ALL:
        for name in ("code", *TEXT_FIELDS[kind.key]):
            yield pytest.param(kind, name, id=f"{kind.key}-{name}")


@pytest.mark.parametrize("kind, field", list(_nul_cases()))
def test_a_null_character_in_a_new_records_text_is_refused(kind, field, keeper):
    args = {"code": "NUL", "name": "Nul", **kind.extra}
    args[field] = f"a\x00{args.get(field) or 'b'}"
    with pytest.raises(ValidationError) as caught:
        kind.create(actor=keeper, reason="Added", **args)
    assert field in caught.value.message_dict
    assert not kind.model.objects.exists()


@pytest.mark.parametrize("kind, field", list(_nul_cases()))
def test_a_null_character_in_a_change_is_refused(kind, field, keeper, existing):
    obj = existing[kind.key]
    value = f"{getattr(obj, field)}\x00" if field != "code" else f"{obj.code}\x00"
    with pytest.raises(ValidationError) as caught:
        kind.change(keeper, obj, **{field: value})
    assert field in caught.value.message_dict
    obj.refresh_from_db()
    assert obj.revision == 1


@pytest.mark.parametrize("kind", ALL, ids=IDS)
def test_a_null_character_in_the_reason_is_refused(kind, keeper, existing):
    obj = existing[kind.key]
    with pytest.raises(ValidationError) as caught:
        kind.change(keeper, obj, reason="Because\x00", name="Renamed")
    assert "reason" in caught.value.message_dict
    with pytest.raises(ValidationError) as caught:
        kind.make(keeper, reason="Added\x00")
    assert "reason" in caught.value.message_dict
    obj.refresh_from_db()
    assert obj.revision == 1


@pytest.mark.parametrize("text", ["a\x01b", "tab\there", "line\nbreak"])
def test_other_control_characters_in_a_note_are_still_saved(keeper, text):
    stain = services.create_stain(
        actor=keeper, code="CTRL", name="Control", kind="other", note=text, reason="Kept"
    )
    assert stain.note == text
    assert StainRevision.objects.get(stain=stain).data["stain"]["note"] == text


def test_the_database_error_a_null_would_have_raised_is_not_reached(keeper):
    """Without the service's check PostgreSQL refuses a NUL in text with a DataError."""
    with pytest.raises(DatabaseError, match="NUL|0x00"), transaction.atomic():
        Stain.objects.create(code="RAW", name="a\x00b", kind="other")


# S6: an unpaired surrogate given to the services is refused, as a null character is; the same
# check covers every text argument of every list (services._text).

UNPAIRED = {
    "high": "a\ud800b",
    "low": "a\udc00b",
    "last": "ab\udfff",
    "pair_as_halves": "a\ud83d\ude00b",  # two halves in a str are not a character
}


def _text_cases():
    for kind in ALL:
        for name in ("code", *TEXT_FIELDS[kind.key], "reason"):
            yield pytest.param(kind, name, id=f"{kind.key}-{name}")


@pytest.mark.parametrize("text", list(UNPAIRED.values()), ids=list(UNPAIRED))
@pytest.mark.parametrize("kind, field", list(_text_cases()))
def test_an_unpaired_surrogate_in_a_new_record_is_refused(kind, field, text, keeper):
    args = {"code": "SUR", "name": "Sur", "reason": "Added", **kind.extra}
    args[field] = text
    with pytest.raises(ValidationError) as caught:
        kind.create(actor=keeper, **args)
    assert caught.value.message_dict == {field: [services.UNSAVABLE]}
    assert not kind.model.objects.exists()


@pytest.mark.parametrize("text", list(UNPAIRED.values()), ids=list(UNPAIRED))
@pytest.mark.parametrize("kind, field", list(_text_cases()))
def test_an_unpaired_surrogate_in_a_change_is_refused(kind, field, text, keeper, existing):
    obj = existing[kind.key]
    data = {"reason": text, "name": "Renamed"} if field == "reason" else {field: text}
    with pytest.raises(ValidationError) as caught:
        kind.change(keeper, obj, **data)
    assert caught.value.message_dict == {field: [services.UNSAVABLE]}
    obj.refresh_from_db()
    assert obj.revision == 1


@pytest.mark.parametrize(
    "text",
    ["\U0001f600 astral", "\ufffd replacement", "\ue000 private use", "\uffff end", "e\u0301"],
    ids=["astral", "replacement", "private_use", "noncharacter", "combining"],
)
@pytest.mark.parametrize("kind", ALL, ids=IDS)
def test_valid_text_next_to_the_surrogates_is_still_saved(kind, text, keeper, existing):
    obj = existing[kind.key]
    changed = kind.change(keeper, obj, reason=f"Why {text}", name=f"Name {text}")
    assert changed.name == f"Name {text}"


def test_a_stain_note_with_an_astral_character_is_frozen_and_checked(keeper):
    stain = services.create_stain(
        actor=keeper, code="ASTRAL", name="Astral", kind="other", note="\U0001f9ea", reason="x"
    )
    revision = stain.revisions.get()
    assert revision.data["stain"]["note"] == "\U0001f9ea"
    assert revision.data_sha256 == revisions.checksum(revision.data)


@pytest.mark.parametrize("value", [None, ""])
def test_a_create_without_a_reason_still_saves(keeper, value):
    assert STAIN.make(keeper, reason=value).pk
