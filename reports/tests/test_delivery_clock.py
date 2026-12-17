"""A clock set back must never keep a copy active or backdate a manual entry."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage

from cases.tests import issued
from clients.portal_cases import portal_cases, portal_versions
from core.models import AuditEvent
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from jobs import outbox
from jobs.models import Notice, NoticeStatus, NotSentReason
from jobs.tests.conftest import locmem as locmem
from reports import delivery
from reports import delivery_selectors as read
from reports.models import CopyWithdrawal, ManualDelivery, ReportDestination
from reports.selectors import version_pdf
from reports.tests.conftest import sign
from reports.tests.test_copy_notices import reader
from reports.tests.test_database import drafted_at
from reports.tests.test_delivery import REASON, add, recording, withdrawal
from reports.tests.test_delivery import link as link
from reports.tests.test_delivery import mixed as mixed
from reports.tests.test_delivery_pages import seen, url

pytestmark = pytest.mark.django_db


@pytest.mark.usefixtures("renderer", "locmem")
def test_withdrawal_ties_future_signature_and_immediately_stops_portal_and_notice_retry(
    accessioner, assigned, supervisor, signer, link, mailoutbox, monkeypatch
):
    ahead = drafted_at(monkeypatch, signer, assigned, delivery._now() + timedelta(hours=1))
    account = reader(link.client, "copied", link.site)
    selected = add(accessioner, assigned, link)
    stale = withdrawal(accessioner, selected)
    version = sign(signer, assigned)
    assert version.signed_at == ahead
    before = version_pdf(supervisor, version.number)
    assert portal_versions(account).get().pk == version.pk
    notice = Notice.objects.get(recipient=account)
    with monkeypatch.context() as patch:
        patch.setattr(EmailMessage, "send", lambda self: 0)
        assert outbox.attempt(notice.pk) == "retrying"
    notice.refresh_from_db()
    assert notice.next_attempt_at < ahead
    with pytest.raises(ValidationError) as refused:
        delivery.withdraw_copy(**stale)
    assert refused.value.code == "changed"

    end = delivery.withdraw_copy(**withdrawal(accessioner, selected))

    assert end.withdrawn_at == ahead and end.withdrawn_by == accessioner
    assert not portal_cases(account).exists() and not portal_versions(account).exists()
    assert not read.portal_pairs(version.pk)
    assert outbox.attempt(notice.pk, now=notice.next_attempt_at) == "not_sent"
    notice.refresh_from_db()
    assert notice.status == NoticeStatus.NOT_SENT and not mailoutbox
    assert notice.not_sent_reason == NotSentReason.NO_LONGER_APPLIES
    assert version_pdf(supervisor, version.number) == before
    assert ReportDestination.objects.get().recipient == selected


@pytest.mark.parametrize("action", ["withdraw", "move", "cancel"])
def test_selection_ahead_of_the_clock_ends_without_advancing_the_case_change(
    action, accessioner, supervisor, case, other_patient, link, monkeypatch
):
    account = reader(link.client, "copied", link.site)
    ahead = delivery._now() + timedelta(hours=1)
    with monkeypatch.context() as patch:
        patch.setattr(delivery, "_now", lambda: ahead)
        selected = add(accessioner, case, link)
    assert portal_cases(account).get() == case
    if action == "withdraw":
        delivery.withdraw_copy(**withdrawal(accessioner, selected))
    else:
        ordinary = add(accessioner, case, link, "print")
        if action == "move":
            change = issued.move_case(
                actor=supervisor, case_id=case.pk, to_patient=other_patient.pk, reason=REASON
            )
        else:
            change = issued.cancel_case(actor=accessioner, case_id=case.pk, reason=REASON)
        assert change.recorded_at < ahead
        assert CopyWithdrawal.objects.get(recipient=ordinary).withdrawn_at == change.recorded_at
    end = CopyWithdrawal.objects.get(recipient=selected)
    assert end.withdrawn_at == selected.added_at == ahead
    assert not portal_cases(account).exists()
    assert AuditEvent.objects.get(
        action="case.copy_withdrawn", after__recipient=selected.pk
    ).after == {"recipient": selected.pk, "withdrawal": end.pk}


def test_an_ordinary_withdrawal_keeps_the_operation_time(accessioner, mixed, monkeypatch):
    version, portal, _, _ = mixed
    selected = ReportDestination.objects.get(pk=portal.pk).recipient
    at = delivery._now()
    assert at > version.signed_at
    monkeypatch.setattr(delivery, "_now", lambda: at)
    end = delivery.withdraw_copy(**withdrawal(accessioner, selected))
    assert end.withdrawn_at == at


def test_first_manual_delivery_must_wait_until_the_signature_time(accessioner, mixed, monkeypatch):
    version, _, printed, _ = mixed
    request = recording(accessioner, version, printed) | {"sent_at": version.signed_at}
    monkeypatch.setattr(delivery, "_now", lambda: version.signed_at - timedelta(microseconds=1))
    with pytest.raises(ValidationError, match="clock"):
        delivery.record_delivery(**request)
    assert not ManualDelivery.objects.exists()
    assert not AuditEvent.objects.filter(action="report.delivery_recorded").exists()
    monkeypatch.setattr(delivery, "_now", lambda: version.signed_at)
    assert delivery.record_delivery(**request).recorded_at == version.signed_at


@pytest.mark.parametrize("void", [False, True], ids=["correction", "void"])
def test_manual_history_refuses_a_backward_clock_but_accepts_a_tie(
    void, accessioner, mixed, monkeypatch
):
    version, _, printed, _ = mixed
    initial = recording(accessioner, version, printed) | {"sent_at": version.signed_at}
    first = delivery.record_delivery(**initial)
    request = {
        "actor": accessioner,
        "version_id": version.pk,
        "destination_id": printed.pk,
        "seen": read.manual_review(accessioner, version.pk, printed.pk).seen,
        "reason": REASON,
        "supersedes_id": first.pk,
    }
    if void:
        action = delivery.void_delivery
    else:
        action = delivery.record_delivery
        request.update(
            sent_at=version.signed_at, endpoint="Synthetic desk B", confirm_endpoint=True
        )
    baseline = AuditEvent.objects.count()
    assert version.signed_at < first.recorded_at
    monkeypatch.setattr(delivery, "_now", lambda: version.signed_at)
    with pytest.raises(ValidationError, match="clock"):
        action(**request)
    assert ManualDelivery.objects.get() == first
    assert AuditEvent.objects.count() == baseline
    monkeypatch.setattr(delivery, "_now", lambda: first.recorded_at)
    second = action(**request)
    assert second.recorded_at == first.recorded_at and second.supersedes == first
    assert second.voided == void


def test_void_page_explains_a_clock_refusal_and_keeps_the_reason(
    client, accessioner, mixed, monkeypatch
):
    version, _, printed, _ = mixed
    first = delivery.record_delivery(**recording(accessioner, version, printed))
    client.force_login(accessioner)
    page = url("delivery_void", version.number, printed.pk)
    request = {"seen": seen(client.get(page)), "reason": REASON}
    monkeypatch.setattr(delivery, "_now", lambda: first.recorded_at - timedelta(microseconds=1))
    response = client.post(page, request)
    assert response.status_code == 200
    form = response.context["form"]
    assert "clock" in str(form.non_field_errors()) and form["reason"].value() == REASON
    assert ManualDelivery.objects.get() == first
