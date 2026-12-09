"""Independent review of feature/gross (b1d850c): block numbers and the database rules behind them,
with and without the service, and the queue's number order.

Kept as regression tests of the review (G01 among them). Synthetic data only.
"""

import threading

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone

from cases.days import laboratory_date
from cases.models import CaseNumberCounter
from histology.models import Block, Grossing
from histology.services import add_blocks, gross_part
from histology.tests.helpers import accession_case
from patients.tests.test_database import Worker, waiting


def _db_error(callable_):
    try:
        with transaction.atomic():
            callable_()
    except DatabaseError:
        return True
    return False


def _insert(cursor, part_id, number, user_id):
    cursor.execute(
        "INSERT INTO histology_block (part_id, number, content_note, created_at, created_by_id, "
        "withdrawn_reason, revision) VALUES (%s, %s, 'raw', now(), %s, '', 1)",
        [part_id, number, user_id],
    )


@pytest.mark.django_db
def test_raw_inserts_cannot_repeat_skip_or_reuse_a_number(grossed, parts, assistant):
    part = parts[0]  # A1, A2 exist
    with connection.cursor() as cursor:
        assert _db_error(lambda: _insert(cursor, part.pk, 2, assistant.pk))  # repeat
        assert _db_error(lambda: _insert(cursor, part.pk, 4, assistant.pk))  # gap
        assert _db_error(lambda: _insert(cursor, part.pk, 0, assistant.pk))
        # Two rows in one statement: 3 then 4 is accepted; 5 then 7 is not.
        cursor.execute(
            "INSERT INTO histology_block (part_id, number, content_note, created_at, "
            "created_by_id, withdrawn_reason, revision) VALUES "
            "(%s, 3, 'raw', now(), %s, '', 1), (%s, 4, 'raw', now(), %s, '', 1)",
            [part.pk, assistant.pk, part.pk, assistant.pk],
        )
        assert _db_error(
            lambda: cursor.execute(
                "INSERT INTO histology_block (part_id, number, content_note, created_at, "
                "created_by_id, withdrawn_reason, revision) VALUES "
                "(%s, 5, 'raw', now(), %s, '', 1), (%s, 7, 'raw', now(), %s, '', 1)",
                [part.pk, assistant.pk, part.pk, assistant.pk],
            )
        )
    assert list(Block.objects.filter(part=part).values_list("number", flat=True)) == [1, 2, 3, 4]
    # queryset.update cannot move a number, a part or the creator, nor delete.
    block = Block.objects.get(part=part, number=4)
    assert _db_error(lambda: Block.objects.filter(pk=block.pk).update(number=9))
    assert _db_error(lambda: Block.objects.filter(pk=block.pk).update(part=parts[1]))
    assert _db_error(lambda: Block.objects.filter(pk=block.pk).delete())
    assert _db_error(lambda: Grossing.objects.all().delete())


@pytest.mark.django_db(transaction=True)
def test_two_raw_inserts_of_the_same_next_number_at_once_give_it_once(grossed, parts, assistant):
    part = parts[0]
    started, release = threading.Event(), threading.Event()

    def first():
        with transaction.atomic(), connection.cursor() as cursor:
            _insert(cursor, part.pk, 3, assistant.pk)
            started.set()
            release.wait(10)

    def second():
        with transaction.atomic(), connection.cursor() as cursor:
            _insert(cursor, part.pk, 3, assistant.pk)

    holder = Worker(first).start()
    assert started.wait(5)
    other = Worker(second).start()
    assert waiting(other, seconds=0.5)  # the unique index makes it wait for the first
    release.set()
    assert holder.join() is None
    assert isinstance(other.join(), IntegrityError)
    assert list(Block.objects.filter(part=part).values_list("number", flat=True)) == [1, 2, 3]


@pytest.mark.django_db(transaction=True)
def test_at_repeatable_read_a_stale_snapshot_cannot_repeat_or_skip_a_number(
    grossed, parts, assistant, case
):
    """The insert rule decides from a read: at REPEATABLE READ its snapshot is older than a
    committed addition. The unique index and the max+1 rule together still give neither a repeat
    nor a gap; and the service refuses that isolation."""
    part = parts[0]
    snapshot_taken, other_done = threading.Event(), threading.Event()
    outcome = {}

    def stale():
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cursor.execute("SELECT count(*) FROM histology_block")  # the snapshot
                snapshot_taken.set()
                other_done.wait(10)
                outcome["repeat"] = _db_error(lambda: _insert(cursor, part.pk, 3, assistant.pk))
                outcome["skip"] = _db_error(lambda: _insert(cursor, part.pk, 4, assistant.pk))

    worker = Worker(stale).start()
    assert snapshot_taken.wait(5)
    add_blocks(actor=assistant, case_id=case.pk, part_id=part.pk, first_number=3, blocks=["x"])
    other_done.set()
    worker.join()
    assert outcome == {"repeat": True, "skip": True}
    assert list(Block.objects.filter(part=part).values_list("number", flat=True)) == [1, 2, 3]


@pytest.mark.django_db
def test_the_queue_sorts_case_numbers_in_issue_order_past_six_digits(
    client, assistant, accessioner, accession_args
):
    """C09 of the accession review, in this batch's own list: the case list was changed to sort
    by prefix, year and sequence (feature/accession 5b3d7cf, CASE_COLUMNS); the grossing queue
    sorts the number as text (histology/views.py QUEUE_COLUMNS)."""
    year = laboratory_date(timezone.now()).year % 100
    CaseNumberCounter.objects.create(key=f"S{year:02d}", last=999998)
    first = accession_case(actor=accessioner, **accession_args())
    second = accession_case(actor=accessioner, **accession_args())
    assert (first.number, second.number) == (f"S{year:02d}-999999", f"S{year:02d}-1000000")
    client.force_login(assistant)
    page = client.get(reverse("histology:queue"), {"sort": "number"})
    rows = [row["case_number"] for row in page.context["page_obj"]]
    assert rows == [first.number, second.number], rows


@pytest.mark.django_db
def test_a_block_label_past_six_digits_and_letter_z(assistant, accessioner, accession_args):
    year = laboratory_date(timezone.now()).year % 100
    CaseNumberCounter.objects.create(key=f"S{year:02d}", last=999999)
    base = accession_args()["parts"][0]
    case = accession_case(actor=accessioner, **accession_args(parts=[{**base}] * 27))
    part = case.parts.order_by("sequence").last()
    assert part.designator == "AA"
    gross_part(
        actor=assistant,
        case_id=case.pk,
        part_id=part.pk,
        description="Synthetic.",
        submission="entire",
        tissue_kept=False,
        blocks=["x", "y"],
    )
    from histology.selectors import case_blocks

    labels = [row.label for row in case_blocks(assistant, case.pk)]
    assert labels == [f"S{year:02d}-1000000-AA1", f"S{year:02d}-1000000-AA2"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_every_change_refuses_a_stricter_isolation(assistant, case, parts, grossed, level):
    from django.core.exceptions import ValidationError

    from attachments.inspection import inspect_bytes
    from histology.services import add_photographs, correct_grossing, withdraw_block

    block = Block.objects.order_by("number").first()
    calls = {
        "gross": lambda: gross_part(
            actor=assistant,
            case_id=case.pk,
            part_id=parts[1].pk,
            description="x",
            submission="none",
            tissue_kept=True,
        ),
        "add": lambda: add_blocks(
            actor=assistant, case_id=case.pk, part_id=parts[0].pk, first_number=3, blocks=["x"]
        ),
        "correct": lambda: correct_grossing(
            actor=assistant,
            case_id=case.pk,
            part_id=parts[0].pk,
            expected_revision=1,
            reason="Synthetic",
            description="Changed.",
            submission="entire",
            tissue_kept=False,
            inking="",
            decalcification="",
        ),
        "withdraw": lambda: withdraw_block(
            actor=assistant,
            case_id=case.pk,
            block_id=block.pk,
            expected_revision=1,
            reason="Synthetic",
        ),
        "photographs": lambda: add_photographs(
            actor=assistant,
            case_id=case.pk,
            part_id=parts[0].pk,
            files=[inspect_bytes("x.txt", b"Synthetic")],
        ),
    }
    for _name, call in calls.items():
        with pytest.raises(ValidationError, match="READ COMMITTED"), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
            call()
    assert (Grossing.objects.count(), Block.objects.count()) == (1, 2)
    assert Block.objects.filter(withdrawn_at__isnull=False).count() == 0
