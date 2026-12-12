"""A hold is independent of the case's stage. Rejection preserves work without advancing it."""

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction

from attachments.services import attach, withdraw_attachment
from cases import corrections
from cases.models import CaseCorrection
from cases.status import ACCESSIONED, CANCELLED, status_of
from core.models import AuditEvent
from emergency.models import EmergencyUseEnd, EndCause
from histology import checking
from histology.microtomy import Cut, cut_slides, prepare_from_part
from histology.models import Block, Grossing, Slide
from histology.selectors import case_slides, grossing_queue, microtomy_queue, staining_queue
from histology.services import add_blocks, add_photographs, withdraw_block
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from histology.tests.test_services import photo
from histology.tests.test_staining_services import check, cut, recut, reject, stain
from reports.tests.conftest import nothing_signed
from requisitions import selectors, services
from requisitions.models import Decision, RejectedPart
from signout.diagnosis import save_diagnosis
from signout.models import DiagnosisRevision

from .helpers import decided, deciding, gross, raised

pytestmark = pytest.mark.django_db


def test_each_hold_needs_its_own_decision(case, parts, accessioner, reason, assistant):
    one = raised(accessioner, case, reason, parts[0])
    two = raised(accessioner, case, reason)
    assert selectors.held_cases(accessioner).get().oldest_hold == one.raised_at
    assert grossing_queue(assistant).get()["holding"]
    assert all(row.holding for row in selectors.part_statuses(assistant, case.pk).values())
    for part in parts:
        with pytest.raises(ValidationError, match="hold"):
            gross(assistant, part)
    assert not Grossing.objects.exists()
    decided(accessioner, two)
    assert selectors.held_cases(accessioner).get() == case
    assert not selectors.part_statuses(assistant, case.pk)[parts[1].pk].holding
    gross(assistant, parts[1], ["Synthetic block"])
    with pytest.raises(ValidationError, match="hold"):
        gross(assistant, parts[0])
    decided(accessioner, one)
    assert not grossing_queue(assistant).get()["holding"]
    gross(assistant, parts[0])
    three = raised(accessioner, case, reason, parts[1])
    args = dict(
        actor=assistant, case_id=case.pk, part_id=parts[1].pk, first_number=2, blocks=["Another"]
    )
    with pytest.raises(ValidationError, match="hold"):
        add_blocks(**args)
    decided(accessioner, three)
    assert len(add_blocks(**args)) == 1
    assert not selectors.held_cases(accessioner).exists()


def test_rejection_changes_whats_outstanding_not_the_historical_count(
    case, parts, accessioner, assistant, reason
):
    issue = raised(accessioner, case, reason, parts[0])
    with pytest.raises(ValidationError, match="Only rejection"):
        decided(accessioner, issue, "reject", cancel=True)
    decision = decided(accessioner, issue, "reject")
    assert decision.parts == ["A"]
    assert status_of(assistant, case) == ACCESSIONED
    row = grossing_queue(assistant).get()
    assert row["part_count"] == 2 and row["to_gross"] == 1 and not row["holding"]
    with pytest.raises(ValidationError, match="rejected"):
        gross(assistant, parts[0])
    with pytest.raises(ValidationError, match="rejected"):
        raised(accessioner, case, reason, parts[0])
    assert not Grossing.objects.exists()
    gross(assistant, parts[1])
    assert status_of(assistant, case) == READY_FOR_REVIEW
    assert not grossing_queue(assistant).exists()
    assert Grossing.objects.get().part_id == parts[1].pk


def test_rejected_work_is_preserved_with_no_new_actions_or_open_steps(
    case, grossed, parts, accessioner, assistant, histotechnologist, he, reason
):
    histo = histotechnologist
    first, second = parts
    a1, a2 = Block.objects.filter(part=first).order_by("number")
    issue = raised(accessioner, case, reason, first)
    old = deciding(accessioner, issue, "reject", reviewed_material=True)
    pending, stained, rejected = cut(histo, case, a1, count=3)
    stain(histo, case, stained)
    reject(histo, case, rejected)
    with pytest.raises(ValidationError, match="out of date"):
        services.decide(**old)
    with pytest.raises(ValidationError, match="Review"):
        decided(accessioner, issue, "reject")
    gross(assistant, second, ["Still in use"])
    b1 = Block.objects.get(part=second)
    live, live_stained = cut(histo, case, b1, count=2)
    stain(histo, case, live_stained)
    assert microtomy_queue(histo).count() == 2
    decided(accessioner, issue, "reject", reviewed_material=True)
    state = selectors.part_statuses(histo, case.pk)[first.pk]
    assert state.rejected and state.grossed and state.blocks == 2 and state.slides == 3
    assert not microtomy_queue(histo).exists()
    assert staining_queue(histo).count() == 1
    for write in (
        lambda: cut_slides(
            actor=histo,
            case_id=case.pk,
            cuts=[Cut(b1.pk, 3, 1), Cut(a2.pk, 1, 1)],
            kind="initial",
            stain=he.pk,
        ),
        lambda: prepare_from_part(
            actor=histo,
            case_id=case.pk,
            part_id=first.pk,
            first=1,
            count=1,
            kind="touch",
            stain=he.pk,
        ),
        lambda: recut(histo, case, rejected),
        lambda: stain(histo, case, live, pending),
        lambda: check(histo, case, live_stained, stained),
        lambda: reject(histo, case, pending),
        lambda: withdraw_block(
            actor=assistant, case_id=case.pk, block_id=a2.pk, expected_revision=1, reason="Test"
        ),
        lambda: add_blocks(
            actor=assistant, case_id=case.pk, part_id=first.pk, first_number=3, blocks=["Test"]
        ),
    ):
        with pytest.raises(ValidationError, match="rejected part"):
            write()
    assert status_of(histo, case) == IN_HISTOLOGY
    stain(histo, case, live)
    check(histo, case, live_stained, live)
    assert status_of(histo, case) == READY_FOR_REVIEW
    assert not staining_queue(histo).exists()
    rows = [row for row in case_slides(histo, case.pk) if row.part_rejected]
    assert len(rows) == 3
    assert not any(row.to_stain or row.to_check or row.awaiting_cut_again for row in rows)
    assert rows[0].stained_at is None and rows[1].checked_at is None and rows[2].to_cut_again
    assert Slide.objects.count() == 5
    assert Block.objects.filter(withdrawn_at__isnull=True).count() == 3


def test_rejection_preserves_open_send_back(
    ready_case, parts, accessioner, signer, histotechnologist, reason
):
    issue = raised(accessioner, ready_case, reason, parts[0])
    old = deciding(accessioner, issue, "reject", reviewed_material=True)
    sent = checking.send_back(
        actor=signer, case_id=ready_case.pk, reason="Review requested.", seen_handoffs=0
    )
    with pytest.raises(ValidationError, match="out of date"):
        services.decide(**old)
    decided(accessioner, issue, "reject", reviewed_material=True)
    assert status_of(signer, ready_case) == IN_HISTOLOGY
    checking.mark_ready_again(actor=histotechnologist, case_id=ready_case.pk, send_back_id=sent.pk)
    assert status_of(signer, ready_case) == READY_FOR_REVIEW


def test_assigned_pathologist_must_revise_shared_draft_before_rejection(
    assigned, parts, accessioner, signer, reason
):
    first, second = (part.pk for part in parts)
    issue = raised(accessioner, assigned, reason, parts[0])
    old = deciding(accessioner, issue, "reject", reviewed_material=True)
    args = dict(actor=signer, case_id=assigned.pk, text="Synthetic finding")
    draft = save_diagnosis(**args, parts=[first, second])
    with pytest.raises(ValidationError, match="out of date"):
        services.decide(**old)
    with pytest.raises(ValidationError, match="assigned pathologist"):
        decided(accessioner, issue, "reject", reviewed_material=True)
    save_diagnosis(**args, diagnosis_id=draft.pk, expected_revision=1, parts=[second])
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(ValidationError, match="rejected"):
        save_diagnosis(**args, parts=[first])
    assert DiagnosisRevision.objects.count() == 2


@pytest.mark.parametrize("whole_case", [False, True])
def test_terminal_rejection_requires_explicit_cancellation_and_complete_decisions(
    case, parts, accessioner, reason, whole_case, monkeypatch, make_use, histotechnologist
):
    use = make_use(histotechnologist, case)
    if not whole_case:
        first = raised(accessioner, case, reason, parts[0])
        decided(accessioner, first, "reject")
    issue = raised(accessioner, case, reason, None if whole_case else parts[1])
    admin = raised(accessioner, case, reason, holding=False)
    with pytest.raises(ValidationError, match="other open"):
        decided(accessioner, issue, "reject", cancel=True)
    decided(accessioner, admin)
    with pytest.raises(ValidationError, match="explicit cancellation"):
        decided(accessioner, issue, "reject")

    def refuse(**kwargs):
        raise RuntimeError("Cancellation refused")

    with monkeypatch.context() as patch:
        patch.setattr(corrections, "cancel_case", refuse)
        with pytest.raises(RuntimeError):
            decided(accessioner, issue, "reject", cancel=True)
    assert not EmergencyUseEnd.objects.exists()
    assert not CaseCorrection.objects.exists()
    assert not Decision.objects.filter(deficiency=issue).exists()
    assert not RejectedPart.objects.filter(part=parts[1]).exists()
    assert not AuditEvent.objects.filter(action="case.cancelled").exists()

    final = decided(accessioner, issue, "reject", cancel=True)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS requisitions_rejection_complete IMMEDIATE")
    assert final.parts == (["A", "B"] if whole_case else ["B"])
    assert RejectedPart.objects.count() == 2
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.CASE
    assert CaseCorrection.objects.get().reason == final.note
    assert AuditEvent.objects.filter(action="part.rejected").count() == 2
    assert AuditEvent.objects.get(action="case.cancelled").actor == accessioner
    assert status_of(accessioner, case) == CANCELLED
    assert not selectors.held_cases(accessioner).exists()
    assert not grossing_queue(accessioner).exists()
    assert not Grossing.objects.exists()
    assert nothing_signed()


def test_postgres_rejects_incomplete_rejection_history(case, accessioner, reason, parts):
    issue = raised(accessioner, case, reason)
    args = dict(
        deficiency=issue,
        note="Reviewed.",
        outcome="reject",
        decided_by=accessioner,
        condition="Test",
        disposition="Test",
    )
    with pytest.raises(DatabaseError), transaction.atomic():
        Decision.objects.create(**args, parts=["A"])
    for count in (0, 1, 2):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            row = Decision.objects.create(**args, parts=["A", "B"])
            for part in parts[:count]:
                RejectedPart.objects.create(part=part, decision=row)
            cursor.execute("SET CONSTRAINTS requisitions_rejection_complete IMMEDIATE")
    assert not Decision.objects.exists() and not RejectedPart.objects.exists()


def test_photographs_cannot_bypass_the_part_rejection(
    case, parts, grossed, assistant, supervisor, accessioner, reason
):
    issue = raised(accessioner, case, reason, parts[0])
    old = deciding(accessioner, issue, "reject", reviewed_material=True)
    args = dict(actor=assistant, case_id=case.pk, part_id=parts[0].pk, files=[photo()])
    (image,) = add_photographs(**args)
    with pytest.raises(ValidationError, match="out of date"):
        services.decide(**old)
    decided(accessioner, issue, "reject", reviewed_material=True)
    with pytest.raises(ValidationError, match="rejected part"):
        add_photographs(**args)
    with pytest.raises(ValidationError, match="rejected part"):
        attach(actor=assistant, owner=grossed, files=[photo()])
    with pytest.raises(ValidationError, match="rejected part"):
        withdraw_attachment(actor=supervisor, attachment_id=image.pk, reason="Withdraw")
    image.refresh_from_db()
    assert image.withdrawn_at is None
