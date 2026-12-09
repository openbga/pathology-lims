"""The database rules of slides (migrations 0003 and 0004), whatever changes them."""

from importlib import import_module

import pytest
from django.db import DatabaseError, connection, transaction

from core.models import AuditEvent
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide

pytestmark = pytest.mark.django_db

INSERT = (
    "INSERT INTO histology_slide "
    "(part_id, block_id, number, kind, cut_at, cut_by_id, revision, stain_revision_id) "
    "VALUES (%s, %s, %s, %s, now(), %s, 1, "
    "CASE WHEN %s = 'unstained' THEN NULL ELSE (SELECT max(id) FROM catalog_stainrevision) END)"
)


@pytest.fixture(autouse=True)
def stained(he):
    """A stain revision for the stained kinds the inserts below name."""
    return he


def refused(sql, params=(), match=None):
    if sql is INSERT and len(params) == 5:
        params = [*params, params[3]]  # the kind decides whether a stain revision is named
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match=match), transaction.atomic():
            cursor.execute(sql, params)


def insert(part, block, number, kind, user):
    with connection.cursor() as cursor:
        cursor.execute(INSERT, [part.pk, block.pk if block else None, number, kind, user.pk, kind])


@pytest.fixture
def blocks(grossed, parts):
    return list(Block.objects.filter(part=parts[0]).order_by("number"))


@pytest.fixture
def slide(histotechnologist, case, blocks):
    return cut_slides(
        actor=histotechnologist, case_id=case.pk, cuts=[Cut(blocks[0].pk, 1, 1)], kind="unstained"
    )[0]


def test_slides_are_never_deleted(slide):
    refused("DELETE FROM histology_slide", match="never deleted")
    assert Slide.objects.count() == 1


@pytest.mark.parametrize(
    "column, value",
    [
        ("number", "9"),
        ("block_id", "NULL"),
        ("part_id", "(SELECT id FROM cases_part WHERE designator = 'B')"),
        ("kind", "'recut'"),
        ("cut_by_id", "(SELECT id FROM accounts_user WHERE username = 'super')"),
        ("cut_at", "now() - interval '1 day'"),
    ],
)
def test_slide_identity_is_fixed(slide, supervisor, column, value):
    refused(f"UPDATE histology_slide SET {column} = {value}", match="keeps its id")
    slide.refresh_from_db()
    assert slide.number == 1 and slide.kind == "unstained" and slide.block_id is not None


def test_revision_may_change(slide):
    with connection.cursor() as cursor:
        cursor.execute("UPDATE histology_slide SET revision = 2")
    slide.refresh_from_db()
    assert slide.revision == 2


@pytest.mark.parametrize("number", [2, 3, 5, 100])
def test_a_number_that_is_not_the_next_of_its_block_is_refused(
    histotechnologist, parts, blocks, number
):
    refused(INSERT, [parts[0].pk, blocks[0].pk, number, "unstained", histotechnologist.pk])
    assert not Slide.objects.exists()


def test_a_repeat_or_a_gap_after_a_slide_is_refused(histotechnologist, parts, blocks, slide):
    refused(
        INSERT,
        [parts[0].pk, blocks[0].pk, 1, "unstained", histotechnologist.pk],
        match="next of its block",
    )
    refused(
        INSERT,
        [parts[0].pk, blocks[0].pk, 3, "unstained", histotechnologist.pk],
        match="next of its block",
    )
    insert(parts[0], blocks[0], 2, "unstained", histotechnologist)
    # The other block counts apart.
    insert(parts[0], blocks[1], 1, "unstained", histotechnologist)
    assert Slide.objects.count() == 3


def test_a_block_slide_in_another_part_is_refused(histotechnologist, parts, blocks):
    refused(
        INSERT,
        [parts[1].pk, blocks[0].pk, 1, "unstained", histotechnologist.pk],
        match="block's part",
    )
    assert not Slide.objects.exists()


def test_part_preparations_are_numbered_among_themselves(histotechnologist, parts, blocks, slide):
    # A block slide A1-1 exists; the part's own first preparation is still number 1.
    refused(
        INSERT,
        [parts[0].pk, None, 2, "touch", histotechnologist.pk],
        match="next of its part",
    )
    insert(parts[0], None, 1, "touch", histotechnologist)
    refused(INSERT, [parts[0].pk, None, 1, "smear", histotechnologist.pk], match="next of its part")
    refused(INSERT, [parts[0].pk, None, 3, "smear", histotechnologist.pk], match="next of its part")
    insert(parts[0], None, 2, "smear", histotechnologist)
    # Block slides go on from their own count, and another part starts at 1.
    insert(parts[0], blocks[0], 2, "unstained", histotechnologist)
    insert(parts[1], None, 1, "touch", histotechnologist)
    assert Slide.objects.count() == 5


@pytest.mark.parametrize("kind", ["touch", "smear", "nonsense"])
def test_a_block_slide_must_be_of_a_block_kind(histotechnologist, parts, blocks, kind):
    refused(
        INSERT,
        [parts[0].pk, blocks[0].pk, 1, kind, histotechnologist.pk],
        match="slide_kind_of_its_source|violates check|too long|invalid",
    )
    assert not Slide.objects.exists()


@pytest.mark.parametrize("kind", ["initial", "level", "deeper", "recut", "unstained"])
def test_a_part_preparation_must_be_of_a_part_kind(histotechnologist, parts, kind):
    refused(INSERT, [parts[0].pk, None, 1, kind, histotechnologist.pk], match="slide_kind")
    assert not Slide.objects.exists()


# --- Reverse guards -----------------------------------------------------------------------------

MIGRATIONS = ("0003_slide", "0004_slide_database_rules")


@pytest.mark.parametrize("migration", MIGRATIONS)
def test_reverse_guard_refuses_while_a_slide_exists(migration, slide):
    guard = import_module(f"histology.migrations.{migration}")
    sql = guard.Migration.operations[-1].reverse_sql
    with connection.cursor() as cursor:
        with pytest.raises(DatabaseError, match=f"Refusing to unapply histology.{migration[:4]}"):
            with transaction.atomic():
                cursor.execute(sql)
    assert Slide.objects.exists() and AuditEvent.objects.filter(action="slide.cut").exists()
    refused("DELETE FROM histology_slide", match="never deleted")


@pytest.mark.parametrize("migration", MIGRATIONS)
def test_reverse_guard_passes_when_no_slide_is_recorded(migration, db):
    guard = import_module(f"histology.migrations.{migration}")
    with connection.cursor() as cursor, transaction.atomic():
        cursor.execute(guard.Migration.operations[-1].reverse_sql)
