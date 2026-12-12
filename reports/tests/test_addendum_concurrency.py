"""Whichever change holds the case first decides the next release or withdrawal."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from accounts.models import CapabilityEnd, User
from accounts.roles import SIGN_OUT_CAPABILITY
from core.models import AuditEvent, SignOff
from reports import delivery, services
from reports.models import CopyWithdrawal, ReportDestination, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from reports.tests.test_delivery import add, withdrawal
from reports.tests.test_delivery import link as link
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


def prepared(signer, case, first):
    shown = services.preview_addendum(signer, case.pk, first.pk, text="Additional findings.")

    def sign_reviewed():
        current = User.objects.get(pk=signer.pk)
        return addendum(current, case, first, seen=shown.seen)

    return sign_reviewed


@pytest.mark.parametrize("competing", ["same request", "colleague", "withdrawal"])
def test_an_addendum_wins_the_case_lock_and_invalidates_the_other_review(
    competing, signer, viewer_signer, drafted, accessioner, link, monkeypatch
):
    recipient = add(accessioner, drafted, link)
    first = sign(signer, drafted)
    sign_once = prepared(signer, drafted, first)
    if competing == "withdrawal":
        request = withdrawal(accessioner, recipient)

        def next_action():
            return delivery.withdraw_copy(**request)

    elif competing == "colleague":
        next_action = prepared(viewer_signer, drafted, first)
    else:
        next_action = sign_once

    rendering, release = Event(), Event()
    render = services.render_pdf

    def held(document):
        rendering.set()
        assert release.wait(timeout=WAIT)
        return render(document)

    monkeypatch.setattr(services, "render_pdf", held)
    with ThreadPoolExecutor(max_workers=2) as pool:
        holder, signature = submit(pool, sign_once)
        try:
            assert rendering.wait(timeout=WAIT)
            pid, other = submit(pool, next_action)
            wait_for_block(pid, holder, other)
        finally:
            release.set()
        second = signature.result(timeout=WAIT)
        with pytest.raises(ValidationError) as refused:
            other.result(timeout=WAIT)
    assert refused.value.code == "changed"
    assert second.number == f"{drafted.number}-R2"
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 2
    )
    assert AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).count() == 1
    assert ReportDestination.objects.filter(recipient=recipient).count() == 2
    assert not CopyWithdrawal.objects.exists()


def test_a_withdrawal_committed_while_waiting_cannot_be_inherited(
    signer, drafted, accessioner, link
):
    recipient = add(accessioner, drafted, link)
    first = sign(signer, drafted)
    sign_reviewed = prepared(signer, drafted, first)
    request = withdrawal(accessioner, recipient)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            delivery.withdraw_copy(**request)
            pid, attempt = submit(pool, sign_reviewed)
            wait_for_block(pid, backend_pid(), attempt)
        with pytest.raises(ValidationError) as refused:
            attempt.result(timeout=WAIT)
    assert refused.value.code == "changed"
    assert ReportVersion.objects.count() == 1
    second = addendum(signer, drafted, first)
    assert second.sequence == 2
    assert not ReportDestination.objects.filter(version_id=second.pk).exists()


@pytest.mark.parametrize("grant", ["role", "permission", "end date"])
def test_the_signer_waits_for_and_observes_a_committing_access_change(signer, drafted, grant):
    first = sign(signer, drafted)
    sign_reviewed = prepared(signer, drafted, first)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if grant == "role":
                signer.groups.clear()
            elif grant == "permission":
                signer.user_permissions.clear()
            else:
                CapabilityEnd.objects.create(
                    user=signer,
                    permission=signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY),
                    ends_at=timezone.now() - timedelta(days=1),
                )
            pid, attempt = submit(pool, sign_reviewed)
            wait_for_block(pid, backend_pid(), attempt)
        with pytest.raises(PermissionDenied):
            attempt.result(timeout=WAIT)
    assert (
        ReportVersion.objects.count() == SignOff.objects.count() == ReportFile.objects.count() == 1
    )
    assert not AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).exists()
