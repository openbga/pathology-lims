"""Local summaries are signed, private originals stay on the send-out."""

import hashlib
import json
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from accounts.models import CapabilityEnd
from accounts.roles import PATIENT_CAPABILITY
from attachments.models import Attachment
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from core import signoffs
from core.models import AuditEvent, SignOff
from custody.tests.helpers import location
from emergency.tests.test_case_moves_and_cancellations import move as move_patient
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from jobs.models import Notice
from jobs.tests.conftest import locmem as locmem
from referrals import directory, dispatch, sources, stopping
from referrals.tests.test_dispatch import correction, sending
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_sources import NAME, NUMBER, SECOND, action, intake
from referrals.tests.test_waiting import stop
from reports import amendments, contacts, content, referrals, services
from reports.models import ReportDestination, ReportFile, ReportVersion
from reports.selectors import version_content, version_pdf
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import PASSWORD, grant_sign_out, sign, signed_in
from reports.tests.test_amendment_contacts import recipient as recipient
from reports.tests.test_amendment_contacts import recording
from reports.tests.test_amendment_release import opening
from reports.tests.test_amendment_release import review as review_change
from reports.tests.test_copy_notices import reader
from reports.tests.test_delivery import add
from reports.tests.test_delivery import link as link
from reports.tests.test_readers import tamper

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

SUMMARY = "Local example summary"
REVISED = "Revised local wording"
LABEL = "Send-out summary"


@pytest.fixture
def sent(slide_case, outside, supervisor):
    case, slide = slide_case
    return dispatch.send(**sending(supervisor, case, outside, slide))


@pytest.fixture
def linked(sent, supervisor, signer):
    case = sent.case
    first = sign(signer, case)
    original = sources.upload(**intake(supervisor, sent))
    return case, first, original


def review(user, case, target, source, **overrides):
    values = dict(text=SUMMARY, referral_source_id=source.pk) | overrides
    return services.preview_addendum(user, case.pk, target.pk, **values)


def issue(user, case, target, source, *, seen=None, **overrides):
    if seen is None:
        seen = review(user, case, target, source, **overrides).seen
    values = dict(text=SUMMARY, referral_source_id=source.pk, password=PASSWORD) | overrides
    with signed_in(user):
        return services.sign_addendum(
            actor=user, case_id=case.pk, target_id=target.pk, seen=seen, **values
        )


def editing(user, case, target):
    amendments.open_amendment(**opening(user, case, target))
    return amendments.amendment_editor(user, case.pk, target.pk)


def save(user, case, target, *, summary=REVISED, values=(), editor=None, **overrides):
    edit = editor or editing(user, case, target)
    proposal = opening(user, case, target) | dict(
        expected_revision=edit.revision,
        source_id=edit.source_id,
        values=[*values, ("referral_summary", summary)],
        referral_token=edit.referral.token,
    )
    return amendments.save_amendment(**(proposal | overrides))


def correct(user, case, target, **overrides):
    revision = save(user, case, target, **overrides)
    shown = review_change(user, case, target, revision.revision)
    assert shown.referral.pk == revision.referral_source_id
    assert shown.values == revision.amendment_values
    return amendment(user, case, target, seen=shown.seen)


def place(user):
    address = location(user, "ANNEX", "external")
    return directory.create_laboratory(
        actor=user,
        code="ANNEX",
        name="Example annex",
        address="Example way\nExample district, Exampleland",
        location_revision_id=address.revisions.get().pk,
    ).revisions.get()


def projection(test, *places):
    return {"test": test, "locations": [{"name": p.name, "address": p.address} for p in places]}


def test_signed_local_summary_uses_the_reviewed_test_and_exact_performing_revisions(
    sent, outside, supervisor, viewer_signer, signer, accessioner, link, billing, caplog
):
    case = sent.case
    second = place(supervisor)
    recipient = add(accessioner, case, link)
    original = sources.upload(
        **intake(supervisor, sent, laboratory_revision_ids=[second.pk, outside.pk])
    )
    assert not referrals.status(viewer_signer, case.pk, sent.pk).signed
    assert referrals.for_addendum(viewer_signer, case.pk, original.pk) is None
    first = sign(signer, case)
    earlier = version_pdf(supervisor, first.number)
    corrected = dispatch.correct(
        **correction(supervisor, sent, test="  Revised example test \nA  ")
    )
    expected = projection(corrected.test, second, outside)
    choice = referrals.status(viewer_signer, case.pk, sent.pk).addendum
    assert choice.current_target_id == first.pk and choice.current_target_number == first.number
    assert choice.pk == original.pk and choice.sequence == 1 and not choice.withdrawn
    assert choice.projection == expected and choice.attachment_id == Attachment.objects.get().pk
    assert not referrals.status(billing, case.pk, sent.pk).addendum
    text = f"  {SUMMARY}\r\nSecond line. "
    shown = review(viewer_signer, case, first, original, text=text)
    assert shown.referral == choice and shown.results == "" and not shown.markers
    assert shown.text == SUMMARY + "\nSecond line."
    directory.update_laboratory(
        actor=supervisor,
        laboratory_id=second.laboratory_id,
        expected_revision=1,
        name="Later example name",
        address="Later example address",
        location_revision_id=second.location_revision_id,
        is_active=False,
        reason="Example closure.",
    )
    added = issue(viewer_signer, case, first, original, text=text, seen=shown.seen)
    record = ReportVersion.objects.get(pk=added.pk)
    assert record.referral_source_id == original.pk and not record.further_completion_id
    assert record.referral_dispatch_revision_id == corrected.pk
    assert record.signed_at >= corrected.recorded_at and signoffs.intact(record.signoff)
    assert version_pdf(supervisor, first.number) == earlier
    assert set(
        ReportDestination.objects.filter(recipient=recipient).values_list("version_id", flat=True)
    ) == {first.pk, added.pk}
    document = version_content(supervisor, added.number)
    body = document["addition"]
    assert body["target"] == first.number and body["changes"] == [LABEL]
    assert body["referral"] == expected and body["text"] == shown.text and body["results"] == ""
    status = referrals.status(billing, case.pk, sent.pk)
    assert status.issued == {original.pk: added.number} and status.current_number == added.number
    assert not status.review_required and not status.can_amend and not status.addendum
    assert referrals.version_link(billing, case.pk, added.pk).source_id == original.pk
    assert referrals.version_link(billing, case.pk, first.pk) is None
    assert referrals.for_addendum(viewer_signer, case.pk, original.pk) is None
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, original, text=text, seen=shown.seen)
    audit = AuditEvent.objects.get(action=services.ADDENDUM_ACTION)
    assert audit.after["referral_source"] == original.pk and audit.actor == viewer_signer
    for private in (
        NUMBER.strip(),
        NAME,
        Attachment.objects.get().sha256,
        corrected.reason,
        "Later example",
    ):
        assert (
            private not in json.dumps(document, ensure_ascii=False) + str(audit.after) + caplog.text
        )
    assert SUMMARY not in str(audit.after) + record.signoff.content


def test_source_target_and_local_summary_are_each_bound_to_the_review(
    linked, viewer_signer, supervisor, signer, sent, drafted, make_user, clinic
):
    case, first, source = linked
    before = review(viewer_signer, case, first, source)
    other = sign(signer, drafted)
    for user in (
        signer,
        supervisor,
        make_user("no-signing", "pathologist", grant=True),
        make_user("portal", client=clinic),
    ):
        with pytest.raises(PermissionDenied):
            review(user, case, first, source)
        with pytest.raises(PermissionDenied):
            issue(user, case, first, source, seen=before.seen)
    with pytest.raises(PermissionDenied):
        referrals.status(user, case.pk, sent.pk)
    with pytest.raises(PermissionDenied):
        referrals.version_link(user, case.pk, first.pk)
    for bad in (True, "1", 0, 2**63, source.pk + 100):
        with pytest.raises(ValidationError):
            review(viewer_signer, case, first, source, referral_source_id=bad)
    for changes in ({"completion_id": 1, "results": "Another result"}, {"results": "Other"}):
        with pytest.raises(ValidationError):
            review(viewer_signer, case, first, source, **changes)
        with pytest.raises(ValidationError):
            issue(viewer_signer, case, first, source, seen=before.seen, **changes)
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, source, seen=before.seen, text=REVISED)
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, source, seen=before.seen, referral_source_id=None)
    with pytest.raises(ValidationError):
        review(viewer_signer, drafted, other, source)
    with pytest.raises(ValidationError):
        review(viewer_signer, case, other, source)
    unrelated = addendum(signer, case, first)
    with pytest.raises(ValidationError):
        review(viewer_signer, case, unrelated, source)
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, source, seen=before.seen)
    changed = amendment(signer, case, first)
    for target in (first, unrelated):
        with pytest.raises(ValidationError):
            review(viewer_signer, case, target, source)
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, changed, source, seen=before.seen)
    updated = review(viewer_signer, case, changed, source)
    assert updated.referral.current_target_id == changed.pk
    assert updated.source_number == changed.number
    added = issue(viewer_signer, case, changed, source, seen=updated.seen)
    assert version_content(supervisor, added.number)["parts"][0]["site"] == "Updated site"


def test_amendment_preserves_the_original_and_attributes_corrections_only_on_this_chain(
    linked, viewer_signer, supervisor, signer, sent, make_user, recipient, accessioner
):
    case, first, source = linked
    added = issue(viewer_signer, case, first, source)
    original = version_content(supervisor, added.number)
    pdf = version_pdf(supervisor, added.number)
    author = grant_sign_out(make_user("correction-author", "pathologist", grant=True))
    edit = editing(author, case, added)
    assert (
        not edit.referral_selected and not edit.referral_required and edit.referral.pk == source.pk
    )
    with pytest.raises(ValidationError):
        save(author, case, added, summary=SUMMARY, editor=edit)
    revised = correct(author, case, added, editor=edit)
    body = version_content(supervisor, revised.number)["amendment"]
    assert body["changes"] == [LABEL]
    assert body["preserved"] == {
        "version": original["version"],
        "signature": original["signature"],
        "target": first.number,
        "text": SUMMARY,
        "results": "",
        "referral": original["addition"]["referral"],
    }
    assert body["referral"] == original["addition"]["referral"] | {
        "summary": REVISED,
        "withdrawn": False,
        "recorder": signoffs.name_of(author),
        "recorded_at": content.iso_instant(revised.signed_at),
        "corrected_in": revised.number,
    }
    entry = contacts.record_contact(**recording(accessioner, revised, recipient))
    unrelated = amendment(signer, case, first, values=[("site:A", "Other wording")])
    history = version_content(supervisor, unrelated.number)["amendment"]
    assert "referral" not in history and history["preserved"] is None
    assert not referrals.version_link(author, case.pk, unrelated.pk)
    assert not editing(author, case, unrelated).referral
    later = amendment(signer, case, revised, values=[("site:A", "Another example")])
    later_body = version_content(supervisor, later.number)["amendment"]
    assert later_body["preserved"] == body["preserved"]
    assert later_body["referral"] == body["referral"]
    assert entry.version_id == revised.pk
    assert referrals.status(author, case.pk, sent.pk).current_number == later.number
    assert referrals.version_link(author, case.pk, later.pk).source_id == source.pk
    final = correct(viewer_signer, case, later, summary="Final wording")
    final_body = version_content(supervisor, final.number)["amendment"]
    assert final_body["preserved"] == body["preserved"]
    assert final_body["referral"]["corrected_in"] == final.number
    assert final_body["referral"]["recorder"] == signoffs.name_of(viewer_signer)
    assert version_content(supervisor, revised.number)["amendment"] == body
    assert version_pdf(supervisor, added.number) == pdf


def test_a_signed_summary_still_asks_for_its_review_after_the_wait_is_stopped(
    linked, sent, viewer_signer, supervisor
):
    case, first, original = linked
    added = issue(viewer_signer, case, first, original)
    sources.withdraw(**action(supervisor, sent))
    before = referrals.status(viewer_signer, case.pk, sent.pk)
    assert before.review_required and before.can_amend
    stopping.stop_waiting(**stop(supervisor, sent))
    assert referrals.status(viewer_signer, case.pk, sent.pk) == before
    page = editing(viewer_signer, case, added)
    assert page.referral.withdrawn and page.referral_required


def test_a_replacement_withdrawal_and_restoration_need_fresh_explicit_signatures(
    linked, sent, viewer_signer, supervisor, signer, billing, caplog
):
    case, first, original = linked
    added = issue(viewer_signer, case, first, original)
    old = version_content(supervisor, added.number)["addition"]
    earlier = version_pdf(supervisor, added.number)
    revision = save(viewer_signer, case, added)
    before = review_change(viewer_signer, case, added)
    second = place(supervisor)
    changed = sources.upload(
        **intake(
            supervisor, sent, SECOND, laboratory_revision_ids=[second.pk], report_number="0002"
        )
    )
    assert not referrals.for_addendum(viewer_signer, case.pk, changed.pk)
    status = referrals.status(viewer_signer, case.pk, sent.pk)
    assert status.review_required and status.current_number == added.number and status.can_amend
    assert status.source_id == changed.pk and not status.addendum
    assert referrals.version_link(billing, case.pk, added.pk).review_required
    with pytest.raises(ValidationError):
        amendment(viewer_signer, case, added, seen=before.seen)
    with pytest.raises(ValidationError):
        review_change(viewer_signer, case, added)
    updated = editing(viewer_signer, case, added)
    assert updated.referral_required and updated.referral_changed and not updated.referral_selected
    assert updated.referral.pk == changed.pk and updated.values == revision.amendment_values
    for token in ("", before.referral.token, "invalid"):
        with pytest.raises(ValidationError):
            save(viewer_signer, case, added, editor=updated, referral_token=token)
    with pytest.raises(PermissionDenied):
        amendment(signer, case, added)
    corrected = correct(viewer_signer, case, added, editor=updated)
    status = referrals.status(billing, case.pk, sent.pk)
    assert not status.review_required and status.issued == {
        original.pk: added.number,
        changed.pk: corrected.number,
    }
    assert not referrals.version_link(billing, case.pk, added.pk).review_required
    assert referrals.version_link(billing, case.pk, corrected.pk).source_id == changed.pk
    signed = version_content(supervisor, corrected.number)["amendment"]
    assert signed["preserved"]["referral"] == old["referral"]
    assert signed["referral"]["locations"] == projection("", second)["locations"]
    assert not signed["referral"]["withdrawn"]
    withdrawal = sources.withdraw(**action(supervisor, sent))
    assert referrals.status(viewer_signer, case.pk, sent.pk).review_required
    page = editing(viewer_signer, case, corrected)
    assert page.referral.withdrawn and page.referral.pk == changed.pk
    assert not page.referral.attachment_id and page.referral_required
    assert not referrals.for_addendum(viewer_signer, case.pk, original.pk)
    assert not referrals.for_addendum(viewer_signer, case.pk, changed.pk)
    withdrawn = correct(viewer_signer, case, corrected, editor=page, summary="Public explanation")
    head = ReportVersion.objects.get(pk=withdrawn.pk).amendment_revision
    assert head.referral_withdrawal == withdrawal and head.referral_source == changed
    body = version_content(supervisor, withdrawn.number)["amendment"]
    assert body["referral"]["withdrawn"] and body["referral"]["summary"] == "Public explanation"
    assert body["preserved"] == signed["preserved"]
    assert not referrals.status(viewer_signer, case.pk, sent.pk).review_required
    restored = sources.upload(**intake(supervisor, sent, SECOND, report_number="0003"))
    assert referrals.status(viewer_signer, case.pk, sent.pk).review_required
    restored_issue = correct(viewer_signer, case, withdrawn, summary=SUMMARY)
    assert referrals.version_link(signer, case.pk, restored_issue.pk).source_id == restored.pk
    restored_body = version_content(supervisor, restored_issue.number)["amendment"]
    assert not restored_body["referral"]["withdrawn"]
    assert restored_body["preserved"] == signed["preserved"]
    assert version_pdf(supervisor, added.number) == earlier
    assert version_content(supervisor, withdrawn.number)["amendment"] == body
    audit = list(
        AuditEvent.objects.filter(action__startswith="report.").values_list("after", flat=True)
    )
    for private in (changed.reason, "Synthetic decision.", NUMBER.strip(), NAME):
        assert private not in str((body, signed, restored_body, audit)) + caplog.text
    for text in (SUMMARY, REVISED, "Public explanation"):
        assert text not in str(audit)


def test_corrected_request_stales_signing_and_requires_review_only_for_printed_changes(
    linked, sent, viewer_signer, supervisor
):
    case, first, source = linked
    before = review(viewer_signer, case, first, source)
    dispatch.correct(**correction(supervisor, sent, tracking_number="000333"))
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, source, seen=before.seen)
    added = issue(viewer_signer, case, first, source)
    dispatch.correct(**correction(supervisor, sent, carrier="Updated courier"))
    assert not referrals.status(viewer_signer, case.pk, sent.pk).review_required
    stale = editing(viewer_signer, case, added)
    new = dispatch.correct(**correction(supervisor, sent, test="Revised example request"))
    with pytest.raises(ValidationError):
        save(viewer_signer, case, added, editor=stale)
    assert referrals.status(viewer_signer, case.pk, sent.pk).review_required
    with pytest.raises(ValidationError):
        amendment(viewer_signer, case, added)
    corrected = correct(viewer_signer, case, added, summary=SUMMARY)
    assert (
        ReportVersion.objects.get(pk=corrected.pk).amendment_revision.referral_dispatch_revision
        == new
    )
    doc = version_content(supervisor, corrected.number)["amendment"]
    assert doc["referral"]["test"] == new.test
    assert doc["preserved"]["referral"]["test"] == before.referral.test


def test_only_the_latest_unwithdrawn_original_can_start_an_addendum(
    linked, sent, viewer_signer, supervisor
):
    case, first, source = linked
    shown = review(viewer_signer, case, first, source)
    newer = sources.upload(**intake(supervisor, sent, SECOND))
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, source, seen=shown.seen)
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, newer, seen=shown.seen)
    current = review(viewer_signer, case, first, newer)
    sources.withdraw(**action(supervisor, sent))
    for choice in (source, newer):
        assert not referrals.for_addendum(viewer_signer, case.pk, choice.pk)
        with pytest.raises(ValidationError):
            issue(viewer_signer, case, first, choice, seen=current.seen)
    assert ReportVersion.objects.count() == 1
    assert not referrals.status(viewer_signer, case.pk, sent.pk).addendum


def test_pre_signature_move_requires_review_and_closed_merge_keeps_the_signed_patient(
    sent, supervisor, signer, viewer_signer, other_patient, duplicate
):
    case = sent.case
    source = sources.upload(**intake(supervisor, sent))
    move_patient(supervisor, case.pk, other_patient)
    case.refresh_from_db()
    first = sign(signer, case)
    with pytest.raises(ValidationError):
        review(viewer_signer, case, first, source)
    verified = sources.review(**action(supervisor, sent, "review"))
    assert verified.patient_id == other_patient.pk and source.patient_id != verified.patient_id
    proposed = review(viewer_signer, case, first, source)
    merge(supervisor, duplicate, other_patient)
    case.refresh_from_db()
    assert case.patient_id == other_patient.pk
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, source, seen=proposed.seen)
    added = issue(viewer_signer, case, first, source)
    assert (
        version_content(supervisor, added.number)["patient"]
        == version_content(supervisor, first.number)["patient"]
    )
    assert ReportVersion.objects.get(pk=added.pk).referral_source.patient_id == source.patient_id


@pytest.mark.parametrize("correction", [False, True])
def test_patient_grant_expires_before_the_signature(linked, viewer_signer, correction):
    case, first, source = linked
    if correction:
        target = issue(viewer_signer, case, first, source)
        save(viewer_signer, case, target)
        seen = review_change(viewer_signer, case, target).seen
    else:
        seen = review(viewer_signer, case, first, source).seen
    grant = viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY)
    CapabilityEnd.objects.create(
        user=viewer_signer, permission=grant, ends_at=timezone.now() - timedelta(days=1)
    )
    with pytest.raises(PermissionDenied):
        if correction:
            amendment(viewer_signer, case, target, seen=seen)
        else:
            issue(viewer_signer, case, first, source, seen=seen)
    assert ReportVersion.objects.count() == (2 if correction else 1)
    if correction:
        with pytest.raises(PermissionDenied):
            editing(viewer_signer, case, target)


@pytest.mark.parametrize(
    "data,changed_digest", [(b"short", False), (SECOND, False), (SECOND, True)]
)
def test_missing_or_changed_file_never_reuses_a_review(linked, viewer_signer, data, changed_digest):
    case, first, source = linked
    shown = review(viewer_signer, case, first, source)
    pk = shown.referral.attachment_id
    tamper("UPDATE attachments_attachmentblob SET data=%s WHERE attachment_id=%s", [data, pk])
    if changed_digest:
        tamper(
            "UPDATE attachments_attachment SET sha256=%s WHERE id=%s",
            [hashlib.sha256(data).hexdigest(), pk],
        )
        assert review(viewer_signer, case, first, source).seen != shown.seen
    else:
        with pytest.raises(ValidationError):
            review(viewer_signer, case, first, source)
    with pytest.raises(ValidationError):
        issue(viewer_signer, case, first, source, seen=shown.seen)
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )


def test_notice_failure_rolls_back_the_whole_issue_and_retry_keeps_details_out_of_mail(
    linked,
    viewer_signer,
    clinic,
    locmem,
    mailoutbox,
    django_capture_on_commit_callbacks,
    monkeypatch,
):
    case, first, source = linked
    recipient = reader(clinic, "summary-recipient")
    shown = review(viewer_signer, case, first, source)
    record = services.report_notices.record_notices

    def fail(version_id):
        record(version_id)
        assert Notice.objects.get(object_id=version_id).recipient == recipient
        assert ReportVersion.objects.get(pk=version_id).referral_source == source
        raise RuntimeError("Example failure")

    with (
        monkeypatch.context() as patch,
        django_capture_on_commit_callbacks(execute=False) as callbacks,
    ):
        patch.setattr(services.report_notices, "record_notices", fail)
        with pytest.raises(RuntimeError, match="Example failure"):
            issue(viewer_signer, case, first, source, seen=shown.seen)
    assert not callbacks and not Notice.objects.exists() and not mailoutbox
    assert (
        ReportVersion.objects.count() == ReportFile.objects.count() == SignOff.objects.count() == 1
    )
    assert not AuditEvent.objects.filter(action=services.ADDENDUM_ACTION).exists()
    with django_capture_on_commit_callbacks(execute=True):
        added = issue(viewer_signer, case, first, source, seen=shown.seen)
        revised = correct(viewer_signer, case, added)
    assert len(mailoutbox) == 2
    for version in (added, revised):
        notice = Notice.objects.get(object_id=version.pk, recipient=recipient)
        assert notice.data == {} and notice.reference == case.number
    for message in mailoutbox:
        assert case.number in message.body and not message.attachments
        for private in (SUMMARY, REVISED, NAME, NUMBER.strip(), shown.referral.test):
            assert private not in message.body + message.subject
