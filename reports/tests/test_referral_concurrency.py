"""The real case lock orders an original, its withdrawal and competing signatures."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.acting import close_access
from accounts.models import CapabilityEnd
from accounts.roles import PATIENT_CAPABILITY, has_capability
from core.models import AuditEvent, SignOff
from referrals import dispatch, sources
from referrals.models import Source, SourceWithdrawal
from referrals.tests.test_dispatch import correction
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_sources import SECOND, action, intake
from reports import referrals, services
from reports.models import ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import grant_sign_out
from reports.tests.test_amendment_release import review as review_change
from reports.tests.test_further_addendum_concurrency import _release_first
from reports.tests.test_referral_release import issue, review, save
from reports.tests.test_referral_release import linked as linked
from reports.tests.test_referral_release import sent as sent
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


def competing_write(user, sent, action_name):
    if action_name == "withdraw":
        return partial(sources.withdraw, **action(user, sent))
    if action_name == "replace":
        return partial(sources.upload, **intake(user, sent, SECOND))
    return partial(dispatch.correct, **correction(user, sent, test="Changed request"))


def signing(user, linked, *, correcting=False):
    case, first, source = linked
    if correcting:
        added = issue(user, case, first, source)
        save(user, case, added)
        shown = review_change(user, case, added)
        return partial(amendment, user, case, added, seen=shown.seen)
    shown = review(user, case, first, source)
    return partial(issue, user, case, first, source, seen=shown.seen)


@pytest.mark.parametrize("competing", ["withdraw", "replace", "request", "sign", "amend"])
def test_signature_first_requires_another_writers_fresh_review(
    linked, sent, viewer_signer, supervisor, make_user, monkeypatch, competing
):
    correcting = competing == "amend"
    release = signing(viewer_signer, linked, correcting=correcting)
    if competing == "sign":
        colleague = grant_sign_out(make_user("example-second-signer", "pathologist", grant=True))
        other = signing(colleague, linked)
    else:
        other = competing_write(supervisor, sent, "withdraw" if correcting else competing)
    made = _release_first(monkeypatch, release, other)
    assert not SourceWithdrawal.objects.exists() and Source.objects.count() == 1
    assert sent.revisions.count() == 1
    assert made.sequence == (3 if correcting else 2)
    assert (
        ReportVersion.objects.count()
        == ReportFile.objects.count()
        == SignOff.objects.count()
        == made.sequence
    )
    assert referrals.status(viewer_signer, sent.case_id, sent.pk).current_number == made.number
    assert AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).count() == 1


@pytest.mark.parametrize(
    ("competing", "correcting", "rollback"),
    [
        ("withdraw", False, False),
        ("replace", False, False),
        ("request", False, False),
        ("withdraw", True, False),
        ("replace", True, False),
        ("withdraw", False, True),
        ("replace", True, True),
    ],
)
def test_waiting_signature_sees_committed_evidence_only(
    linked, sent, viewer_signer, supervisor, competing, correcting, rollback
):
    release = signing(viewer_signer, linked, correcting=correcting)
    change = competing_write(supervisor, sent, competing)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            change()
            pid, waiting = submit(pool, release)
            wait_for_block(pid, backend_pid(), waiting)
            if rollback:
                transaction.set_rollback(True)
        if rollback:
            made = waiting.result(timeout=WAIT)
            assert made.sequence == (3 if correcting else 2)
            assert not SourceWithdrawal.objects.exists() and Source.objects.count() == 1
        else:
            with pytest.raises(ValidationError) as refused:
                waiting.result(timeout=WAIT)
            assert refused.value.code == "changed"
            assert (
                ReportVersion.objects.count() == SignOff.objects.count() == (2 if correcting else 1)
            )
            assert not AuditEvent.objects.filter(
                action=services.AMENDMENT_ACTION if correcting else services.ADDENDUM_ACTION
            ).exists()


@pytest.mark.parametrize("correcting", [False, True])
@pytest.mark.parametrize("crossing", [False, True])
def test_a_waiting_signature_checks_the_direct_grant_at_its_transaction_start(
    linked, viewer_signer, correcting, crossing
):
    """Changing an end holds the access gate. The clock agrees in Python and SQL."""
    release = signing(viewer_signer, linked, correcting=correcting)
    grant = viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            close_access([viewer_signer.pk])
            before = services._database_clock()
            pid, waiting = submit(pool, release)
            wait_for_block(pid, backend_pid(), waiting)
            end = services._database_clock() if crossing else before
            CapabilityEnd.objects.create(user=viewer_signer, permission=grant, ends_at=end)
        if crossing:
            # Entered the signing transaction while the grant was still valid.
            assert waiting.result(timeout=WAIT).signed_at >= end
        else:
            with pytest.raises(PermissionDenied):
                waiting.result(timeout=WAIT)
    assert not has_capability(viewer_signer, PATIENT_CAPABILITY)
    assert ReportVersion.objects.count() == 1 + int(correcting) + int(crossing)
