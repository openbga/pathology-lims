"""Checking, readiness, sign-out and recuts use the effective slide membership."""

import pytest
from django.core.exceptions import ValidationError

from cases.status import status_of
from core import signoffs
from core.models import AuditEvent
from custody.models import CustodyEvent
from histology.checking import (
    handoffs,
    histology_work,
    mark_ready_again,
    record_checked,
    record_stained,
    reject_slide,
    send_back,
)
from histology.microtomy import Cut, cut_again, cut_slides
from histology.models import Slide
from histology.selectors import case_slides, staining_queue
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from reports.models import ReportFile, ReportVersion
from reports.tests.conftest import nothing_signed, seen_by, sign
from stain_runs import selectors, services
from stain_runs.tests.helpers import abandon_args, close, scan, scan_args, start

pytestmark = pytest.mark.django_db


def test_record_stained_never_clears_required_gate_for_direct_batch_or_scan(
    roster, supervisor, case, material
):
    required, direct, _ = roster
    ordinary = material.slide
    record_stained(actor=supervisor, case_id=case.pk, slides=[required, direct, ordinary])
    assert not selectors.to_repeat(supervisor).exists()
    rows = {row.pk: row for row in case_slides(supervisor, case.pk)}
    assert rows[ordinary.pk].can_check and rows[ordinary.pk].to_check
    assert all(rows[s.pk].to_check and not rows[s.pk].can_check for s in (required, direct))
    assert not rows[material.aside.pk].control
    for slides, by_scan in [([ordinary, required], False), ([required], False), ([direct], True)]:
        with pytest.raises(ValidationError, match="acceptable control"):
            record_checked(actor=supervisor, case_id=case.pk, slides=slides, by_scan=by_scan)
    assert not Slide.objects.filter(checked_at__isnull=False).exists()
    assert not AuditEvent.objects.filter(action="slide.checked").exists()
    assert not CustodyEvent.objects.exists()
    record_checked(actor=supervisor, case_id=case.pk, slides=[ordinary])
    pk = start(supervisor, direct, required)
    scan(supervisor, pk, direct)
    close(supervisor, pk)
    with pytest.raises(ValidationError, match="acceptable control"):
        record_checked(actor=supervisor, case_id=case.pk, slides=[direct, required])
    assert not Slide.objects.get(pk=direct.pk).checked_at
    record_checked(actor=supervisor, case_id=case.pk, slides=[direct], by_scan=True)
    assert CustodyEvent.objects.get(action="checked").checked_slide_id == direct.pk


def test_failure_stays_in_queue_and_replacement_cannot_inherit_another_slides_result(
    roster, supervisor, another_case, required_stain
):
    case = another_case
    slide = roster[-1]
    pk = start(supervisor, slide)
    scan(supervisor, pk, slide)
    close(supervisor, pk, "unacceptable")
    assert status_of(supervisor, case) == IN_HISTOLOGY
    (row,) = case_slides(supervisor, case.pk)
    assert row.to_check and not row.can_check and row.control.blocked
    assert staining_queue(supervisor).get(case_pk=case.pk)["to_check"] == 1
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=row.revision,
        reason="Example correction.",
        to_cut_again=True,
    )
    assert not selectors.to_repeat(supervisor).exists()
    assert staining_queue(supervisor).get(case_pk=case.pk)["to_cut_again"] == 1
    replacement = cut_again(
        actor=supervisor, case_id=case.pk, slide_id=slide.pk, first=2, stain=required_stain.pk
    )
    record_stained(actor=supervisor, case_id=case.pk, slides=[replacement])
    with pytest.raises(ValidationError, match="acceptable control"):
        record_checked(actor=supervisor, case_id=case.pk, slides=[replacement])
    new = start(supervisor, replacement)
    scan(supervisor, new, replacement)
    close(supervisor, new)
    record_checked(actor=supervisor, case_id=case.pk, slides=[replacement])
    assert status_of(supervisor, case) == READY_FOR_REVIEW
    assert not staining_queue(supervisor).filter(case_pk=case.pk).exists()
    old, current = case_slides(supervisor, case.pk)
    assert old.control.latest.run_id == pk and old.rejected
    assert current.control.latest.run_id == new and current.replaces == old.code


def _additional_slide(user, case, first, stain):
    return cut_slides(
        actor=user,
        case_id=case.pk,
        cuts=[Cut(first.block_id, 2, 1)],
        kind="initial",
        stain=stain.pk,
    )[0]


def test_failed_control_cannot_restore_readiness_or_sign_out(
    renderer, slide_case, signer, supervisor, required_stain
):
    case, first = slide_case
    old = seen_by(signer, case)
    sent = send_back(
        actor=supervisor, case_id=case.pk, reason="Example review.", seen_handoffs=handoffs(case.pk)
    )
    extra = _additional_slide(supervisor, case, first, required_stain)
    pk = start(supervisor, extra)
    scan(supervisor, pk, extra)
    close(supervisor, pk, "missing")
    with pytest.raises(ValidationError, match="not complete"):
        mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=sent.pk)
    with pytest.raises(ValidationError):
        sign(signer, case, seen=old)
    assert nothing_signed()
    later = start(supervisor, extra)
    scan(supervisor, later, extra)
    close(supervisor, later)
    record_checked(actor=supervisor, case_id=case.pk, slides=[extra])
    mark_ready_again(actor=supervisor, case_id=case.pk, send_back_id=sent.pk)
    assert status_of(supervisor, case) == READY_FOR_REVIEW
    with pytest.raises(ValidationError) as error:
        sign(signer, case, seen=old)
    assert error.value.code == "changed"
    sign(signer, case)
    assert ReportVersion.objects.count() == 1


def test_abandonment_after_rejection_invalidates_earlier_send_back_and_sign_forms(
    renderer, slide_case, signer, supervisor, required_stain
):
    case, first = slide_case
    slide = _additional_slide(supervisor, case, first, required_stain)
    pk = start(supervisor, slide)
    scan(supervisor, pk, slide)
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=slide.pk,
        expected_revision=slide.revision,
        reason="No further work.",
        to_cut_again=False,
    )
    assert status_of(supervisor, case) == READY_FOR_REVIEW
    old = seen_by(signer, case)
    work = histology_work(case.pk)
    services.abandon(**abandon_args(supervisor, pk))
    assert histology_work(case.pk) > work
    with pytest.raises(ValidationError, match="changed"):
        send_back(
            actor=supervisor,
            case_id=case.pk,
            reason="Example review.",
            seen_handoffs=handoffs(case.pk),
            seen_work=work,
        )
    with pytest.raises(ValidationError) as error:
        sign(signer, case, seen=old)
    assert error.value.code == "changed" and nothing_signed()


def test_abandonment_is_run_only_after_sign_out(
    renderer, slide_case, signer, supervisor, required_stain
):
    case, first = slide_case
    extra = _additional_slide(supervisor, case, first, required_stain)
    pk = start(supervisor, extra)
    scan(supervisor, pk, extra)
    late = scan_args(supervisor, pk, extra)
    reject_slide(
        actor=supervisor,
        case_id=case.pk,
        slide_id=extra.pk,
        expected_revision=extra.revision,
        reason="No further work.",
        to_cut_again=False,
    )
    stale = abandon_args(supervisor, pk)
    sign(signer, case)
    version = ReportVersion.objects.get()
    pdf = ReportFile.objects.get()
    original = list(Slide.objects.filter(part__case=case).values())
    with pytest.raises(ValidationError, match="changed"):
        services.abandon(**stale)
    with pytest.raises(ValidationError) as error:
        services.scan(**late)
    assert error.value.code == "closed"
    services.abandon(**abandon_args(supervisor, pk))
    assert list(Slide.objects.filter(part__case=case).values()) == original
    saved = ReportVersion.objects.get()
    assert saved.content_sha256 == version.content_sha256 and signoffs.intact(saved.signoff)
    assert ReportFile.objects.get().pdf_sha256 == pdf.pdf_sha256
