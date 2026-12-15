"""Hold one writer until PostgreSQL reports a competing release or correction waiting."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from core.models import AuditEvent, SignOff
from cytology.models import GynecologyScreen
from cytology.primary import record_primary
from cytology.tests.conftest import screener as screener
from cytology.tests.primary_helpers import choices, form, grant, revise, screen
from cytology.tests.rescreen_helpers import complete_review
from histology.tests.test_staining_services import reject
from jobs.models import Notice
from reports import services
from reports.models import GynecologyRelease, ReportFile, ReportVersion
from reports.selectors import preview_gynecology
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import nothing_signed
from reports.tests.gynecology_helpers import issue, supervise
from reports.tests.test_copy_notices import reader
from reports.tests.test_further_addendum_concurrency import _release_first
from reports.tests.test_gynecology_release import assign
from reports.tests.test_gynecology_release import direct as direct
from reports.tests.test_gynecology_release import ready as ready
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.services import assign_case

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


@pytest.mark.parametrize("other", ["duplicate", "void", "reject"])
def test_first_signature_closes_competing_case_changes(
    ready, direct, screener, histotechnologist, monkeypatch, other, clinic
):
    reader(clinic, "example-order-reader")
    signing = partial(issue, screener, ready, seen=preview_gynecology(screener, ready.pk).seen)
    if other == "duplicate":
        pending = signing
    elif other == "void":
        pending = partial(
            record_primary, **form(screener, ready, action="void", reason="Withdraw example.")
        )
    else:
        pending = partial(reject, histotechnologist, ready, ready.parts.first().slides.get())
    made = _release_first(monkeypatch, signing, pending)
    assert GynecologyScreen.objects.get() == direct
    assert GynecologyRelease.objects.get().screen == direct
    assert ReportVersion.objects.get().pk == made.pk
    assert ReportFile.objects.get().pk == made.pk
    assert SignOff.objects.get().record_id == made.pk
    assert AuditEvent.objects.filter(action=services.AUDIT_ACTION).count() == 1
    assert Notice.objects.get().object_id == made.pk


@pytest.mark.parametrize("change", ["withdraw", "rollback", "choice", "void", "hold", "role"])
def test_waiting_signer_rechecks_authority_choices_and_work(
    ready, direct, supervisor, screener, change, accessioner, reason
):
    attempt = partial(issue, screener, ready, seen=preview_gynecology(screener, ready.pk).seen)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change in ("withdraw", "rollback"):
                grant(supervisor, screener, False)
            elif change == "choice":
                newer = revise(supervisor, direct.interpretation, allow_release=False)
                revise(supervisor, newer, allow_release=True)
            elif change == "void":
                screen(screener, ready, action="void", reason="Recheck example.")
            elif change == "hold":
                decided(accessioner, raised(accessioner, ready, reason))
            else:
                screener.groups.clear()
            pid, pending = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), pending)
            if change == "rollback":
                transaction.set_rollback(True)
        if change == "rollback":
            assert pending.result(timeout=WAIT).pk == ReportVersion.objects.get().pk
            return
        with pytest.raises(PermissionDenied if change == "role" else ValidationError):
            pending.result(timeout=WAIT)
    assert nothing_signed() and not GynecologyRelease.objects.exists()


@pytest.mark.parametrize("change", ["assignment", "grant", "first_authority"])
def test_waiting_supervisor_rechecks_both_accounts_and_the_assignment(
    ready, supervisor, screener, signer, viewer_signer, change, make_user
):
    screen(screener, ready, *choices(supervisor))
    complete_review(make_user, ready)
    assigned = assign(ready, supervisor, supervise(signer))
    attempt = partial(issue, signer, ready, seen=preview_gynecology(signer, ready.pk).seen)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "assignment":
                assign_case(
                    actor=supervisor,
                    case_id=ready.pk,
                    pathologist=viewer_signer.pk,
                    seen=assigned.pk,
                    reason="Reassign example.",
                )
            elif change == "grant":
                signer.user_permissions.clear()
            else:
                grant(supervisor, screener)
            pid, pending = submit(pool, attempt)
            wait_for_block(pid, backend_pid(), pending)
        expected = ValidationError if change == "first_authority" else PermissionDenied
        with pytest.raises(expected):
            pending.result(timeout=WAIT)
    assert nothing_signed() and not GynecologyRelease.objects.exists()
