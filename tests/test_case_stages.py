"""When a case moved from one stage to the next (cases.stages): what each change records, and what
it leaves alone. The consultation and cytology suites check their own routes in assert_stage and
states."""

from unittest.mock import patch

import pytest
from django.db import DatabaseError, IntegrityError, transaction

from cases import stages
from cases.models import StageChange
from cases.status import open_codes, status_of
from cases.tests.issued import cancel_case
from further_work import services as further
from further_work.tests.test_domain import action, placement
from histology.checking import handoffs, mark_ready_again, send_back
from histology.microtomy import cut_again
from histology.models import Block
from histology.services import withdraw_block
from histology.tests.helpers import accession_case
from histology.tests.test_staining_services import cut, done, reject
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403 - the assigned slide case and its fixtures
from reports.tests.conftest import sign
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, gross, raised

pytestmark = pytest.mark.django_db
START = ["accessioned", "in_histology", "ready_for_review"]


def passed(case):
    """The stages recorded for `case`, in order, each naming the one before it."""
    rows = list(StageChange.objects.filter(case=case).order_by("pk"))
    assert [row.previous_id for row in rows] == [None, *(row.pk for row in rows)][: len(rows)]
    assert [row.reached_at for row in rows] == sorted(row.reached_at for row in rows)
    return [row.stage for row in rows]


def test_every_open_stage_counts_in_one_column():
    covered = [code for codes in stages.COVERS.values() for code in codes]
    assert sorted(covered) == sorted(open_codes())


def test_the_history_follows_a_case_out_of_review_and_back(
    slide_case, signer, histotechnologist, synthetic_pdf
):
    case, slide = slide_case
    assert passed(case) == START
    sent = send_back(
        actor=signer, case_id=case.pk, reason="Recut the block.", seen_handoffs=handoffs(case.pk)
    )
    assert passed(case) == [*START, "in_histology"]
    # Work that leaves the case where it was adds nothing.
    reject(histotechnologist, case, slide)
    slide.refresh_from_db()
    cut_again(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        first=2,
        stain=slide.stain_revision.stain_id,
    )
    done(histotechnologist, case, slide.replacement)
    assert passed(case) == [*START, "in_histology"]
    mark_ready_again(actor=histotechnologist, case_id=case.pk, send_back_id=sent.pk)
    # A rejection during review takes the case back without a send-back.
    (extra,) = cut(histotechnologist, case, slide.block)
    done(histotechnologist, case, extra)
    again = [*START, *["in_histology", "ready_for_review"] * 2]
    assert passed(case) == again
    # Signing closes the case: the report version keeps that time.
    sign(signer, case)
    assert status_of(signer, case) == "signed_out" and passed(case) == again


def test_further_work_and_withdrawn_material_move_the_case(slide_case, signer, histotechnologist):
    case, slide = slide_case
    order = further.place(**placement(case, slide, signer))
    assert passed(case) == [*START, "further_work"]
    further.cancel(**action(signer, order, "cancel"), reason="No longer needed.")
    assert passed(case) == [*START, "further_work", "ready_for_review"]


def test_parts_grossed_rejected_and_blocks_withdrawn_move_the_case(
    case, parts, assistant, supervisor, reason
):
    assert passed(case) == ["accessioned"]
    gross(assistant, parts[0], blocks=["Bisected"])
    assert passed(case) == ["accessioned", "at_grossing"]
    # The last part to gross is refused: nothing is left to gross.
    decided(supervisor, raised(supervisor, case, reason, parts[1]), "reject")
    assert passed(case) == ["accessioned", "at_grossing", "in_histology"]
    block = Block.objects.get(part=parts[0])
    withdraw_block(
        actor=assistant,
        case_id=case.pk,
        block_id=block.pk,
        expected_revision=block.revision,
        reason="Recorded twice.",
    )
    assert passed(case)[2:] == ["in_histology", "ready_for_review"]


def test_a_refused_change_and_a_cancellation_record_no_stage(
    slide_case, signer, supervisor, accessioner, accession_args
):
    case, _ = slide_case
    with (
        patch("histology.checking.record_event", side_effect=RuntimeError),
        pytest.raises(RuntimeError),
    ):
        send_back(actor=signer, case_id=case.pk, reason="Recut.", seen_handoffs=handoffs(case.pk))
    assert passed(case) == START
    other = accession_case(actor=accessioner, **accession_args())
    cancel_case(actor=supervisor, case_id=other.pk, reason="Received twice.")
    assert passed(other) == ["accessioned"]


def test_a_case_from_before_the_history_never_starts_one(
    accessioner, accession_args, assistant, punch, formalin
):
    with patch("cases.stages.start"):
        case = accession_case(
            actor=accessioner,
            **accession_args(
                parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}]
            ),
        )
    gross(assistant, case.parts.get())
    assert status_of(assistant, case) == "ready_for_review" and passed(case) == []


def test_a_stage_change_is_kept_and_recorded_only_with_its_change(slide_case):
    case, _ = slide_case
    rows = StageChange.objects.filter(case=case)
    for change in (lambda: rows.update(stage="accessioned"), rows.last().delete):
        with (
            pytest.raises(DatabaseError, match="cannot be updated or deleted"),
            transaction.atomic(),
        ):
            change()
    with pytest.raises(IntegrityError, match="starts_once"), transaction.atomic():
        StageChange.objects.create(case=case, stage="x", reached_at=rows[0].reached_at)
    assert passed(case) == START


@pytest.mark.django_db(transaction=True)
def test_a_stage_is_refused_outside_a_transaction(case):
    with pytest.raises(RuntimeError, match="transaction"):
        stages.note(case.pk)
