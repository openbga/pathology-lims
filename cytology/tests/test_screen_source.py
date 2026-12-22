"""Screening evidence must keep identifying the reviewed source, cell block and slides."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import F

from cases.models import Part, StageChange
from cases.tests import issued
from cases.tests.test_correction_services import other_patient as other_patient
from cytology.screening import record_screening
from cytology.workflow import has_workflow
from histology.models import Block, Slide
from histology.tests.conftest import he as he
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, done, reject
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

from .screen_helpers import block, details, form, rows, screen
from .screen_helpers import checked_direct as checked_direct
from .test_screen_coverage import states

pytestmark = pytest.mark.django_db


def correct_source(actor, part, value):
    issued.correct_part(
        actor=actor,
        case_id=part.case_id,
        part_id=part.pk,
        site_text=value,
        reason="Corrected the source.",
    )


def test_a_correction_cannot_cover_another_source_change_at_the_same_revision(
    screener, cyto_case, cyto_parts, checked_direct, accessioner
):
    part = cyto_parts[0]
    correct_source(accessioner, part, "Revised source.")
    claim = form(screener, cyto_case)
    # Within the correction transaction, the existing case guard already
    # sees a correction naming site_text. Each change still needs a revision.
    source = Part.objects.filter(pk=part.pk)
    with pytest.raises(IntegrityError, match="part revision"), transaction.atomic():
        source.update(site_text="Different source.")
    first = record_screening(**claim)
    with pytest.raises(IntegrityError, match="part revision"), transaction.atomic():
        source.update(site_text="Another source.")
    assert source.get().site_text == "Revised source."
    assert rows(screener, cyto_case)["A-1"].current.pk == first.pk


def test_a_source_correction_cannot_be_undone_by_restoring_a_screened_revision(
    screener, cyto_case, cyto_parts, checked_direct, accessioner, histotechnologist, he
):
    user, case, (a, b) = screener, cyto_case, cyto_parts
    details(user, b)
    cell = block(user, b)
    done(histotechnologist, case, *cut(histotechnologist, case, cell))
    first = screen(user, case)
    other = screen(user, case, "B1")
    previous = form(user, case, action="void", reason="Earlier review.")
    assert states(user, case)[-1]
    correct_source(accessioner, a, "New source.")
    with pytest.raises(IntegrityError, match="part revision"), transaction.atomic():
        Part.objects.filter(pk=a.pk).update(revision=first.part_revision)
    assert not states(user, case)[-1]
    correct_source(accessioner, a, a.site_text)
    current = rows(user, case)
    assert current["A-1"].pending and current["A-1"].head.pk == first.pk
    assert current["B1"].current.pk == other.pk
    with pytest.raises(ValidationError) as refused:
        record_screening(**previous)
    assert refused.value.code == "stale"
    latest = screen(user, case, reason="Reviewed the corrected source.")
    assert latest.part_revision == first.part_revision + 2 and states(user, case)[-1]


def test_block_contents_stay_fixed_and_its_reviewed_revision_cannot_be_reused(
    screener, cyto_case, cyto_parts, histotechnologist, he
):
    user, case, part = screener, cyto_case, cyto_parts[0]
    details(user, part)
    cell = block(user, part)
    done(histotechnologist, case, *cut(histotechnologist, case, cell))
    target = Block.objects.filter(pk=cell.pk)
    claim = form(user, case, "A1")
    with pytest.raises(IntegrityError, match="cell block"), transaction.atomic():
        target.update(content_note="Other contents.")
    first = record_screening(**claim)
    for revision in (cell.revision, cell.revision + 1):
        with pytest.raises(IntegrityError, match="cell block"), transaction.atomic():
            target.update(content_note="Other contents.", revision=revision)
    assert target.get().content_note == cell.content_note
    target.update(revision=F("revision") + 1)
    with pytest.raises(IntegrityError, match="cell block"), transaction.atomic():
        target.update(revision=first.preparation_revision)
    item = rows(user, case)["A1"]
    assert item.pending and item.changed and item.head.pk == first.pk


@pytest.mark.parametrize("code", ["A-1", "B1"])
@pytest.mark.parametrize("rejected", [False, True])
def test_a_slide_cannot_return_to_a_screened_revision_even_after_rejection(
    code, rejected, screener, cyto_case, cyto_parts, checked_direct, histotechnologist, he
):
    user, case, part = screener, cyto_case, cyto_parts[1]
    details(user, part)
    (child,) = cut(histotechnologist, case, block(user, part))
    done(histotechnologist, case, child)
    direct = screen(user, case)
    cell = screen(user, case, "B1")
    assert states(user, case)[-1]
    slide, record = (checked_direct, direct) if code == "A-1" else (child, cell)
    reviewed = record.slides.get().revision
    target = Slide.objects.filter(pk=slide.pk)
    if rejected:
        reject(histotechnologist, case, slide, to_cut_again=False)
    else:
        target.update(revision=F("revision") + 1)
    with pytest.raises(IntegrityError, match="slide revision"), transaction.atomic():
        target.update(revision=reviewed)
    assert target.get().revision > reviewed and not states(user, case)[-1]
    item = rows(user, case)[code]
    assert item.current is None and item.head.slides[0].revision == reviewed
    if not rejected:
        screen(user, case, code, reason="Reviewed the updated slide.")
        assert states(user, case)[-1]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("commit", [True, False])
def test_a_waiting_revision_write_compares_the_committed_source(
    commit, screener, cyto_case, cyto_parts, checked_direct, accessioner
):
    part = cyto_parts[0]
    first = screen(screener, cyto_case)

    def restore_revision():
        return Part.objects.filter(pk=part.pk).update(revision=first.part_revision)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            correct_source(accessioner, part, "Changed while waiting.")
            pid, waiting = submit(pool, restore_revision)
            wait_for_block(pid, backend_pid(), waiting)
            if not commit:
                transaction.set_rollback(True)
        if commit:
            with pytest.raises(IntegrityError, match="part revision"):
                waiting.result(timeout=WAIT)
        else:
            assert waiting.result(timeout=WAIT) == 1
    assert rows(screener, cyto_case)["A-1"].pending is commit


@pytest.mark.django_db(transaction=True)
def test_source_guards_leave_legacy_and_surgical_material_on_their_existing_route(
    accessioner, accession_args, nongyn, histotechnologist, he
):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("cytology", None)])
        with patch("cases.stages.start"):  # no stage history then either
            legacy = accession_case(actor=accessioner, **accession_args(case_type=nongyn))
    finally:
        MigrationExecutor(connection).migrate(heads)
    ordinary = accession_case(actor=accessioner, **accession_args())
    for case in (legacy, ordinary):
        assert not has_workflow(case.pk)
        part = case.parts.get()
        cell = Block.objects.create(
            part=part, number=1, content_note="Original.", created_by=histotechnologist
        )
        (slide,) = cut(histotechnologist, case, cell)
        done(histotechnologist, case, slide)
        with transaction.atomic():
            correct_source(accessioner, part, "Corrected source.")
            assert Part.objects.filter(pk=part.pk).update(site_text="Revised again.") == 1
            assert Block.objects.filter(pk=cell.pk).update(content_note="Revised.") == 1
            assert Slide.objects.filter(pk=slide.pk).update(revision=1) == 1


def test_each_change_that_opens_or_ends_review_is_recorded_as_a_stage(
    screener,
    cyto_case,
    cyto_parts,
    checked_direct,
    histotechnologist,
    he,
    supervisor,
    other_patient,
    accessioner,
):
    user, case = screener, cyto_case

    def passed():
        return list(
            StageChange.objects.filter(case=case).order_by("pk").values_list("stage", flat=True)
        )

    details(user, cyto_parts[1])
    done(histotechnologist, case, *cut(histotechnologist, case, block(user, cyto_parts[1])))
    screen(user, case)
    assert passed() == ["accessioned", "in_histology"]
    screen(user, case, "B1")
    expected = ["accessioned", "in_histology", "ready_for_review"]
    assert passed() == expected
    # A later part record, a corrected source and a move each end the coverage of a screening.
    details(user, cyto_parts[0], "Revised observation.", reason="Clearer.")
    assert passed() == [*expected, "in_histology"]
    screen(user, case, reason="Read again.")
    correct_source(accessioner, cyto_parts[0], "Revised source.")
    screen(user, case, reason="Read again.")
    issued.move_case(
        actor=supervisor, case_id=case.pk, to_patient=other_patient.pk, reason="Wrong record."
    )
    assert passed() == [*expected, *["in_histology", "ready_for_review"] * 2, "in_histology"]
