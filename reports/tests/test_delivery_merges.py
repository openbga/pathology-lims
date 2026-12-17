"""A merge moves open cases and only links cases already closed."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from cases.models import Case, CaseCorrection
from cases.tests import issued, test_patient_merges
from cases.tests.test_patient_merges import evidence, merge
from clients.portal_cases import portal_cases, portal_versions
from clients.tests import test_copy_portal
from core.models import AuditEvent
from emergency.models import EmergencyUseEnd, EndCause
from emergency.tests import conftest as emergency
from histology.tests.helpers import accession_case
from jobs.models import Notice
from patients.models import PatientMerge
from reports import copies, delivery
from reports import delivery_selectors as read
from reports.models import CopyWithdrawal, DeliveryMethod, ReportVersion
from reports.selectors import portal_pdf, version_content, version_pdf
from reports.tests import test_delivery
from reports.tests.addenda import addendum
from reports.tests.conftest import IDENTIFIER_VALUE, sign
from reports.tests.test_delivery import REASON, add, recording, selection
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

kept = test_patient_merges.duplicate
link = test_delivery.link
reader = test_copy_portal.reader
grant_emergency = emergency.grant_emergency
user_with_emergency = emergency.user_with_emergency
make_use = emergency.make_use


def test_merge_withdraws_every_method_only_on_the_case_that_moves(
    supervisor, accessioner, case, accession_args, patient, kept, link, reader
):
    own = accession_case(actor=accessioner, **accession_args(patient=kept))
    retained = add(accessioner, own, link)
    selected = [add(accessioner, case, link, method) for method in DeliveryMethod.values]
    assert set(portal_cases(reader).values_list("pk", flat=True)) == {own.pk, case.pk}

    result = merge(supervisor, kept, patient)

    correction = CaseCorrection.objects.get(case=case, merge_id=result.pk)
    assert Case.objects.get(pk=case.pk).patient_id == kept.pk
    assert copies.selected().get() == retained
    assert portal_cases(reader).get() == own
    ends = CopyWithdrawal.objects.filter(
        withdrawn_by=supervisor,
        withdrawn_at=correction.recorded_at,
        reason="Case moved to another patient.",
        recipient__patient=patient,
    )
    assert set(ends.values_list("recipient_id", flat=True)) == {row.pk for row in selected}
    events = AuditEvent.objects.filter(
        actor=supervisor,
        action="case.copy_withdrawn",
        object_type="cases.case",
        object_id=str(case.pk),
    ).order_by("after__withdrawal")
    assert list(events.values_list("after", flat=True)) == [
        {"recipient": end.recipient_id, "withdrawal": end.pk} for end in ends.order_by("pk")
    ]
    assert not Notice.objects.exists()


def test_merge_ends_a_future_selection_now_without_postdating_other_history(
    supervisor,
    accessioner,
    case,
    patient,
    kept,
    link,
    reader,
    user_with_emergency,
    make_use,
    monkeypatch,
):
    ahead = delivery._now() + timedelta(hours=1)
    with monkeypatch.context() as patch:
        patch.setattr(delivery, "_now", lambda: ahead)
        portal = add(accessioner, case, link)
    printed = add(accessioner, case, link, "print")
    use = make_use(user_with_emergency, case)
    assert portal_cases(reader).get() == case

    result = merge(supervisor, kept, patient)

    move = CaseCorrection.objects.get(case=case, merge_id=result.pk)
    assert move.recorded_at < ahead and move.to_patient_id == kept.pk
    assert EmergencyUseEnd.objects.get(use=use, cause=EndCause.CASE).ended_at == move.recorded_at
    assert CopyWithdrawal.objects.get(recipient=printed).withdrawn_at == move.recorded_at
    assert CopyWithdrawal.objects.get(recipient=portal).withdrawn_at == portal.added_at == ahead
    assert not copies.selected().exists() and not portal_cases(reader).exists()


def test_closed_links_keep_the_signed_release_and_prior_cancellation(
    supervisor,
    accessioner,
    drafted,
    another_case,
    patient,
    kept,
    signer,
    renderer,
    link,
    reader,
    user_with_emergency,
    make_use,
):
    for method in DeliveryMethod.values:
        add(accessioner, drafted, link, method)
        add(accessioner, another_case, link, method)
    issued.cancel_case(actor=accessioner, case_id=another_case.pk, reason=REASON)
    cancelled = read.copy_recipients(accessioner, another_case.pk)
    version = sign(signer, drafted)
    _, printed, fax = read.delivery_destinations(accessioner, version.pk)
    delivery.record_delivery(**recording(accessioner, version, printed))
    destinations = read.delivery_destinations(accessioner, version.pk)
    content = version_content(supervisor, version.number)
    facts, pdf = version_pdf(supervisor, version.number)
    queued = Notice.objects.values().get(
        recipient=reader, object_id=version.pk, report_client=link.client
    )
    use = make_use(user_with_emergency, drafted)

    result = merge(supervisor, kept, patient)

    assert not result.case_numbers
    assert set(result.linked_case_numbers) == {drafted.number, another_case.number}
    assert Case.objects.filter(patient=patient).count() == 2
    assert EmergencyUseEnd.objects.get(use=use).cause == EndCause.MERGE
    assert read.copy_recipients(accessioner, another_case.pk) == cancelled
    assert CopyWithdrawal.objects.count() == 3
    assert version_content(supervisor, version.number) == content
    assert version_pdf(supervisor, version.number) == (facts, pdf)
    assert read.delivery_destinations(accessioner, version.pk) == destinations
    assert read.portal_pairs(version.pk) == {(link.client_id, link.site_id)}
    assert portal_cases(reader).get() == drafted
    assert portal_pdf(reader, version.number) == (version.pk, pdf)
    assert Notice.objects.values().get() == queued
    reader.portal_access.sites.set([test_copy_portal.another_site(link).site])
    assert not portal_cases(reader).exists() and not portal_versions(reader).exists()
    assert read.pending_versions(accessioner).get().pk == version.pk
    delivery.record_delivery(**recording(accessioner, version, fax))
    assert not read.pending_versions(accessioner).exists()


def test_an_addendum_after_merge_keeps_the_signed_patient_and_reissues_selected_copies(
    supervisor, accessioner, drafted, identified, kept, signer, renderer, link, reader
):
    portal = add(accessioner, drafted, link)
    add(accessioner, drafted, link, "print")
    first = sign(signer, drafted)
    _, printed = read.delivery_destinations(accessioner, first.pk)
    delivery.record_delivery(**recording(accessioner, first, printed))
    original = read.delivery_destinations(accessioner, first.pk)
    content = version_content(supervisor, first.number)
    assert content["patient"]["identifier"]["value"] == IDENTIFIER_VALUE
    issued_pdf = portal_pdf(reader, first.number)
    assert issued_pdf == (first.pk, version_pdf(supervisor, first.number)[1])

    result = merge(supervisor, kept, identified)
    assert result.linked_case_numbers == (drafted.number,) and result.identifiers_moved == 1
    assert portal_pdf(reader, first.number) == issued_pdf
    second = addendum(signer, drafted, first)

    assert Case.objects.get(pk=drafted.pk).patient_id == identified.pk
    assert version_content(supervisor, first.number) == content
    assert version_content(supervisor, second.number)["patient"] == content["patient"]
    assert portal_pdf(reader, first.number) == issued_pdf
    assert portal_pdf(reader, second.number) == (
        second.pk,
        version_pdf(supervisor, second.number)[1],
    )
    assert read.delivery_destinations(accessioner, first.pk) == original
    later = read.delivery_destinations(accessioner, second.pk)
    for earlier, current in zip(original, later, strict=True):
        assert current.pk != earlier.pk and current.recipient_id == earlier.recipient_id
        assert current.party == earlier.party and current.history == ()
    assert later[1].pending and read.pending_versions(accessioner).get().pk == second.pk
    assert sorted(Notice.objects.filter(recipient=reader).values_list("object_id", flat=True)) == [
        first.pk,
        second.pk,
    ]

    delivery.withdraw_copy(**test_delivery.withdrawal(accessioner, portal))
    for version in (first, second):
        with pytest.raises(ReportVersion.DoesNotExist):
            portal_pdf(reader, version.number)
    assert read.pending_versions(accessioner).get().pk == second.pk


@pytest.mark.parametrize("action", ["merge", "move", "cancel"])
def test_failed_withdrawal_audit_rolls_back_the_whole_change(
    action, supervisor, accessioner, case, patient, kept, link, reader, monkeypatch
):
    add(accessioner, case, link)
    fax = add(accessioner, case, link, "fax")
    before = AuditEvent.objects.count()
    record = delivery.record_event

    def fail_second(**event):
        if event["after"]["recipient"] == fax.pk:
            raise RuntimeError("Synthetic audit failure")
        return record(**event)

    monkeypatch.setattr(delivery, "record_event", fail_second)
    with pytest.raises(RuntimeError, match="Synthetic audit failure"):
        if action == "merge":
            merge(supervisor, kept, patient)
        elif action == "move":
            issued.move_case(actor=supervisor, case_id=case.pk, to_patient=kept.pk, reason=REASON)
        else:
            issued.cancel_case(actor=accessioner, case_id=case.pk, reason=REASON)
    assert not PatientMerge.objects.exists() and not CaseCorrection.objects.exists()
    assert not CopyWithdrawal.objects.exists() and AuditEvent.objects.count() == before
    assert portal_cases(reader).get().patient_id == patient.pk


@pytest.mark.django_db(transaction=True)
def test_merge_withdraws_a_copy_committed_while_it_waited(
    supervisor, accessioner, case, patient, kept, link, reader
):
    token = evidence(supervisor, kept, patient)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            recipient = add(accessioner, case, link)
            worker, attempt = submit(pool, lambda: merge(supervisor, kept, patient, token=token))
            wait_for_block(worker, backend_pid(), attempt)
        result = attempt.result(timeout=WAIT)
    assert result.case_numbers == (case.number,)
    assert CopyWithdrawal.objects.get().recipient == recipient
    assert not portal_cases(reader).exists()


@pytest.mark.django_db(transaction=True)
def test_copy_confirmation_waiting_for_a_merge_cannot_follow_the_case(
    supervisor, accessioner, case, patient, kept, link, reader
):
    request = selection(accessioner, case, link)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            merge(supervisor, kept, patient)
            worker, attempt = submit(pool, lambda: delivery.add_copy(**request))
            wait_for_block(worker, backend_pid(), attempt)
        with pytest.raises(ValidationError) as refused:
            attempt.result(timeout=WAIT)
    assert refused.value.code == "changed"
    assert not copies.selected().exists() and not portal_cases(reader).exists()


def test_a_supervisor_losing_the_patient_grant_cannot_end_copies_by_merging(
    supervisor, accessioner, case, patient, kept, link, reader
):
    recipient = add(accessioner, case, link)
    token = evidence(supervisor, kept, patient)
    supervisor.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        merge(supervisor, kept, patient, token=token)
    assert not PatientMerge.objects.exists() and not CopyWithdrawal.objects.exists()
    assert read.open_portal_copies().get() == recipient and portal_cases(reader).get() == case
