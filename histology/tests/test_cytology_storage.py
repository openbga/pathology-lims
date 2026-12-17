"""The preparation guard applies to direct SQL as well as normal material services."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from cases.days import laboratory_date
from cases.selectors import case_facts
from cases.status import ACCESSIONED, status_of
from cases.tests.issued import cancel_case
from catalog.selectors import current_revision
from core.models import AuditEvent
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.workflow import has_workflow
from histology.checking import reject_slide
from histology.cytology import preparation_options, record_cell_block, record_direct
from histology.microtomy import prepare_from_part
from histology.models import CYTOLOGY_ONLY, Block, Grossing, Slide
from histology.selectors import grossing_cases
from histology.services import gross_part
from histology.status import READY_FOR_REVIEW
from histology.tests.helpers import accession_case
from histology.tests.test_cytology import block_args, direct_args
from histology.tests.test_staining_services import done, gross
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised

pytestmark = pytest.mark.django_db


def insert_slide(part, actor, revision, *, kind="cytospin", number=1, block=None, replaces=None):
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO histology_slide
               (part_id, block_id, number, kind, cut_at, cut_by_id, revision,
                stain_revision_id, replaces_id)
               VALUES (%s, %s, %s, %s, now(), %s, 1, %s, %s)""",
            [part.pk, block, number, kind, actor.pk, revision.pk, replaces],
        )


def insert_block(part, actor):
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO histology_block
               (part_id, number, content_note, created_at, created_by_id,
                revision, withdrawn_reason)
               VALUES (%s, 1, 'Example', now(), %s, 1, '')""",
            [part.pk, actor.pk],
        )


@pytest.mark.parametrize("kind", CYTOLOGY_ONLY)
def test_database_requires_the_workflow_and_a_direct_source(parts, cyto_parts, screener, he, kind):
    revision = current_revision(he)
    with (
        pytest.raises(IntegrityError, match="requires the cytology workflow"),
        transaction.atomic(),
    ):
        insert_slide(parts[0], screener, revision, kind=kind)
    cell = record_cell_block(**block_args(screener, cyto_parts[0]))
    with pytest.raises(IntegrityError, match="slide_kind_of_its_source"), transaction.atomic():
        insert_slide(cyto_parts[0], screener, revision, kind=kind, block=cell.pk)
    insert_slide(cyto_parts[0], screener, revision, kind=kind)
    slide = Slide.objects.get()
    for change in ({"kind": "smear"}, {"part": cyto_parts[1]}, {"block": cell}, {"number": 2}):
        with pytest.raises(IntegrityError, match="keeps its id"), transaction.atomic():
            Slide.objects.filter(pk=slide.pk).update(**change)


def test_database_replacement_preserves_direct_kind_and_ancestry(
    screener, cyto_parts, he, histotechnologist
):
    a, b = cyto_parts
    original = record_direct(**direct_args(screener, a, he))
    reject_slide(
        actor=histotechnologist,
        case_id=a.case_id,
        slide_id=original.pk,
        expected_revision=1,
        reason="Incorrect entry.",
        to_cut_again=True,
    )
    replace = partial(
        insert_slide, actor=histotechnologist, revision=current_revision(he), replaces=original.pk
    )
    with pytest.raises(IntegrityError, match="direct preparation kind"), transaction.atomic():
        replace(a, number=2, kind="smear")
    with pytest.raises(IntegrityError, match="comes from the block or part"), transaction.atomic():
        replace(b)
    replace(a, number=2)
    assert Slide.objects.get(replaces=original).kind == original.kind


def test_database_blocks_gross_only_conflicts_in_both_directions(screener, cyto_parts, assistant):
    a, b = cyto_parts
    insert_block(a, screener)
    gross = dict(grossed_by=assistant, description="Example", tissue_kept=False, submission="none")
    with pytest.raises(IntegrityError, match="active cell block"), transaction.atomic():
        Grossing.objects.create(part=a, **gross)
    Grossing.objects.create(part=b, **gross)
    with pytest.raises(IntegrityError, match="gross examination only"), transaction.atomic():
        insert_block(b, screener)
    Grossing.objects.create(part=a, **(gross | {"submission": "representative"}))
    with pytest.raises(IntegrityError, match="active cell block"), transaction.atomic():
        Grossing.objects.filter(part=a).update(submission="none")


def test_database_rechecks_case_hold_rejection_and_closure(
    screener, cyto_case, cyto_parts, accessioner, reason, he
):
    a, b = cyto_parts
    opened = raised(accessioner, cyto_case, reason)
    with pytest.raises(IntegrityError, match="requisition hold"), transaction.atomic():
        insert_block(a, screener)
    # A hold on blocks does not change the existing rule for direct slides.
    insert_slide(a, screener, current_revision(he))
    decided(accessioner, opened)
    issue = raised(accessioner, cyto_case, reason, a)
    decided(accessioner, issue, "reject", reviewed_material=True)
    for part, number in ((a, 2), (b, 1)):
        if part == b:
            cancel_case(actor=accessioner, case_id=cyto_case.pk, reason="Example cancellation.")
        with (
            pytest.raises(IntegrityError, match="open case and an active part"),
            transaction.atomic(),
        ):
            insert_slide(part, screener, current_revision(he), number=number)
        with (
            pytest.raises(IntegrityError, match="open case and an active part"),
            transaction.atomic(),
        ):
            insert_block(part, screener)
    assert Slide.objects.count() == 1 and not Block.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_migration_respects_the_cutover_even_for_an_earlier_receipt(
    client, accessioner, accession_args, nongyn, histotechnologist, screener, he, assistant
):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    revision = current_revision(he)
    args = accession_args(case_type=nongyn)
    try:
        executor.migrate([("cytology", None)])
        legacy = accession_case(actor=accessioner, **args)
        before = legacy.parts.get()
        insert_slide(before, histotechnologist, revision, kind="smear")
        history = list(Slide.objects.values())
        MigrationExecutor(connection).migrate(heads)
        assert list(Slide.objects.values()) == history
        assert not has_workflow(legacy.pk) and not preparation_options(screener, legacy.pk)
        assert not case_facts(assistant, legacy.pk).cytology_workflow
        assert grossing_cases(assistant).get() == legacy
        client.force_login(screener)
        assert client.get(reverse("cytology:screening")).context["page_obj"].paginator.count == 0
        with (
            pytest.raises(IntegrityError, match="requires the cytology workflow"),
            transaction.atomic(),
        ):
            insert_slide(before, screener, revision, number=2)
        regular = prepare_from_part(
            actor=histotechnologist,
            case_id=legacy.pk,
            part_id=before.pk,
            first=2,
            count=1,
            kind="smear",
            stain=he,
        )
        assert regular[0].number == 2
        done(histotechnologist, legacy, *Slide.objects.filter(part=before))
        assert status_of(assistant, legacy) == ACCESSIONED
        gross(assistant, legacy, before, [], submission="none")
        assert status_of(assistant, legacy) == READY_FOR_REVIEW
        earlier = timezone.now() - timedelta(days=7)
        case = accession_case(
            actor=accessioner,
            **(args | dict(received_at=earlier, collected_on=laboratory_date(earlier))),
        )
        part = case.parts.get()
        assert has_workflow(case.pk) and case.received_at < legacy.received_at
        assert case_facts(assistant, case.pk).cytology_workflow
        assert not grossing_cases(assistant).exists()
        for action, kwargs in (
            (record_direct, direct_args(screener, part, he)),
            (record_cell_block, block_args(screener, part)),
        ):
            with pytest.raises(ValidationError) as error:
                action(**(kwargs | {"case_id": legacy.pk, "part_id": before.pk}))
            assert error.value.code == "workflow"
        record_direct(**direct_args(screener, part, he))
        queue = client.get(reverse("cytology:screening")).context["page_obj"]
        assert [row["number"] for row in queue] == [case.number]
        with pytest.raises(DatabaseError, match="Refusing to unapply histology.0008"):
            MigrationExecutor(connection).migrate([("histology", "0007_slide_period_indexes")])
        assert Slide.objects.filter(part=part, kind="cytospin").exists()
    finally:
        MigrationExecutor(connection).migrate(heads)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["slide", "block"])
@pytest.mark.parametrize("competing", ["number", "cancel", "role"])
def test_waiting_submissions_recheck_commits(
    screener, cyto_parts, he, histotechnologist, assistant, accessioner, action, competing
):
    part = cyto_parts[0]
    save = (
        partial(record_direct, **direct_args(screener, part, he))
        if action == "slide"
        else partial(record_cell_block, **block_args(screener, part))
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if competing == "role":
                screener.groups.clear()
            elif competing == "cancel":
                cancel_case(actor=accessioner, case_id=part.case_id, reason="Example closure.")
            elif action == "slide":
                prepare_from_part(
                    actor=histotechnologist,
                    case_id=part.case_id,
                    part_id=part.pk,
                    first=1,
                    count=1,
                    kind="smear",
                    stain=he,
                )
            else:
                gross_part(
                    actor=assistant,
                    case_id=part.case_id,
                    part_id=part.pk,
                    description="Example",
                    submission="entire",
                    tissue_kept=False,
                    blocks=["First"],
                )
            pid, waiting = submit(pool, save)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(PermissionDenied if competing == "role" else ValidationError) as refusal:
            waiting.result(timeout=WAIT)
    if competing != "role":
        assert refusal.value.code == ("closed" if competing == "cancel" else "stale")
    assert Block.objects.count() + Slide.objects.count() == int(competing == "number")
    assert not AuditEvent.objects.filter(
        actor=screener, action__in=("block.created", "slide.cut")
    ).exists()
