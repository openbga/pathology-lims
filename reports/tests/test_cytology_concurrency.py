"""Competing signatures and bench changes with actual PostgreSQL lock waits."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from cases.tests.issued import cancel_case
from cytology.models import Screening
from cytology.screening import record_screening
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import details, form, screen
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from histology.cytology import record_cell_block, record_direct
from histology.models import Block, Slide
from histology.tests.test_cytology import block_args, direct_args
from histology.tests.test_staining_services import reject
from reports import content, selectors
from reports.models import ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import nothing_signed, seen_by, sign
from reports.tests.test_cytology_database import original_body
from reports.tests.test_cytology_release import REASON, REVISED
from reports.tests.test_cytology_release import ready as ready
from reports.tests.test_database import insert_file, insert_version
from reports.tests.test_further_addendum_concurrency import _release_first
from reports.tests.test_review_round1_handoffs import (
    WAIT,
    backend_pid,
    sign_claim,
    submit,
    wait_for_block,
)
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import raised
from signout.services import assign_case

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


@pytest.mark.parametrize(
    "action",
    [
        "correction",
        "void",
        "detail",
        "rejection",
        "move",
        "hold",
        "cancel",
        "reassign",
        "grant",
        "rollback",
    ],
)
def test_a_waiting_signer_rechecks_the_committed_case_and_held_account(
    action,
    ready,
    signer,
    viewer_signer,
    screener,
    cyto_parts,
    supervisor,
    accessioner,
    reason,
    other_patient,
    histotechnologist,
):
    case, part = ready, cyto_parts[1]
    shown = selectors.preview_content(signer, case.pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if action == "correction":
                screen(screener, case, action="correct", notes="Private change.", reason=REASON)
            elif action in {"void", "rollback"}:
                screen(screener, case, action="void", reason=REASON)
            elif action == "detail":
                details(screener, part, REVISED, REASON)
            elif action == "rejection":
                reject(histotechnologist, case, Slide.objects.get(part=part), to_cut_again=False)
            elif action == "move":
                move(supervisor, case.pk, other_patient)
            elif action == "hold":
                raised(accessioner, case, reason)
            elif action == "cancel":
                cancel_case(actor=accessioner, case_id=case.pk, reason=REASON)
            elif action == "reassign":
                assignment = assign_case(
                    actor=supervisor,
                    case_id=case.pk,
                    pathologist=viewer_signer.pk,
                    seen=case.assignments.get().pk,
                    reason=REASON,
                )
                assign_case(
                    actor=supervisor,
                    case_id=case.pk,
                    pathologist=signer.pk,
                    seen=assignment.pk,
                    reason=REASON,
                )
            else:
                signer.user_permissions.clear()
            pid, waiting = submit(pool, sign_claim, signer, case, shown.seen)
            wait_for_block(pid, backend_pid(), waiting)
            if action == "rollback":
                transaction.set_rollback(True)
        if action == "rollback":
            issue = waiting.result(timeout=WAIT)
            frozen = selectors.version_content(viewer_signer, issue.number)
            assert shown.content["cytology"]["parts"] == frozen["cytology"]["parts"]
            assert Screening.objects.count() == 3
            return
        if action == "grant":
            with pytest.raises(PermissionDenied):
                waiting.result(timeout=WAIT)
        else:
            with pytest.raises(ValidationError) as refused:
                waiting.result(timeout=WAIT)
            expected = {"correction": "changed", "reassign": "changed", "hold": "held"}
            assert refused.value.code == expected.get(action, "not_ready")
    assert nothing_signed()


@pytest.mark.parametrize("change", ["screen", "direct", "block"])
def test_an_issue_under_way_closes_a_waiting_material_change(
    change, ready, signer, screener, cyto_parts, he, monkeypatch
):
    claim = seen_by(signer, ready)
    part = cyto_parts[1]
    if change == "screen":
        waiting = partial(record_screening, **form(screener, ready, action="void", reason=REASON))
    elif change == "direct":
        waiting = partial(record_direct, **direct_args(screener, part, he))
    else:
        waiting = partial(record_cell_block, **block_args(screener, part))
    issued = _release_first(monkeypatch, partial(sign, signer, ready, seen=claim), waiting)
    assert ReportVersion.objects.get().pk == issued.pk
    assert (Screening.objects.count(), Slide.objects.count(), Block.objects.count()) == (3, 5, 1)


def test_a_raw_signer_waits_then_rechecks_coverage(ready, signer, screener):
    valid = original_body(ready, signer, timezone.now())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            void = screen(screener, ready, action="void", reason=REASON)
            at = content.local_instant(void.recorded_at)
            valid["signature"]["signed_at"] = valid["cytology"]["review"]["signed_at"] = at

            def write():
                with transaction.atomic():
                    key, _ = insert_version(ready, signer, document=valid, at=void.recorded_at)
                    insert_file(key)

            pid, waiting = submit(pool, write)
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(IntegrityError) as refused:
            waiting.result(timeout=WAIT)
    assert refused.value.__cause__.diag.constraint_name == "reports_reportversion_reviewed_cytology"
    assert nothing_signed()
