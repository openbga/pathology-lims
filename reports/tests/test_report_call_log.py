"""Every new signed issue takes one fresh, limited snapshot. All data is synthetic."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from cases.tests.test_correction_services import correct, move
from cases.tests.test_correction_services import other_patient as other_patient
from clients.models import PortalAccess
from core.lab_profile import save_call_log_placement, save_identity
from core.models import AuditEvent, CallLogPlacement, SignOff
from jobs.models import Notice
from jobs.tests.conftest import locmem as locmem
from reports import amendments, call_selectors, calls, content, selectors, services
from reports.models import PRINTED_CALL_LOG, AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import sign, signed_in
from reports.tests.test_amendment_contacts import person
from reports.tests.test_amendment_release import opening, review
from reports.tests.test_call_history import (
    DESCRIPTION,
    MESSAGE,
    REASON,
    raising,
    recording,
    voiding,
)
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_copy_notices import reader
from reports.tests.test_review_round1_storage import archive

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]
AFTER = CallLogPlacement.AFTER_DIAGNOSES
BEFORE = CallLogPlacement.BEFORE_SIGNATURE
OFF = CallLogPlacement.OFF
KINDS = ("original", "addendum", "amendment")
STEP = timedelta(microseconds=1)


@pytest.fixture
def place(make_user, lab):
    manager = make_user("print-manager", "admin")

    def change(placement):
        return save_call_log_placement(actor=manager, placement=placement, reason=REASON)

    return change


def opened(actor, case, target):
    options = opening(actor, case, target, reason="Correct the record of communication.")
    amendments.open_amendment(**options)
    edit = amendments.amendment_editor(actor, case.pk, target.pk)
    return {
        **options,
        "source_id": edit.source_id,
        "expected_revision": edit.revision,
        "values": [],
        "correct_call_log": True,
    }


def proposal(kind, signer, case):
    """Review and sign the same proposed issue again after a change to its sources."""
    if kind == "original":
        return (
            lambda: selectors.preview_content(signer, case.pk),
            lambda seen: sign(signer, case, seen=seen),
        )
    first = sign(signer, case)
    if kind == "addendum":
        return (
            lambda: services.preview_addendum(
                signer, case.pk, first.pk, text="Additional findings."
            ),
            lambda seen: addendum(signer, case, first, seen=seen),
        )
    saved(signer, case, first)
    return lambda: review(signer, case, first), lambda seen: amendment(
        signer, case, first, seen=seen
    )


@pytest.mark.parametrize("kind", KINDS)
def test_a_review_binds_changes_even_when_no_section_will_print(
    kind, drafted, signer, accessioner, recipient, place, viewer_signer
):
    preview, issue = proposal(kind, signer, drafted)
    start = preview()
    assert start == preview()
    before = archive(ReportVersion, ReportFile, SignOff)
    call = calls.record_call(**recording(accessioner, drafted, recipient))
    calls.void_call(**voiding(accessioner, call))
    after_call = preview()
    assert after_call.seen != start.seen
    place(AFTER)
    empty = preview()
    place(OFF)
    final = preview()
    assert len({p.seen for p in (start, after_call, empty, final)}) == 4
    for stale in (start, after_call, empty):
        with pytest.raises(ValidationError) as exc:
            issue(stale.seen)
        assert exc.value.code == "changed"
        assert archive(*before) == before
    current = issue(final.seen)
    assert "call_log" not in selectors.version_content(viewer_signer, current.number)


@pytest.mark.parametrize(
    "received, zone, expected",
    [
        (
            datetime(2025, 11, 2, 5, 30, 1, 234567, tzinfo=UTC),
            "America/New_York",
            ("2025-11-02 01:30:01.234567 (UTC-04:00)", "2025-11-02 01:30:01.234567 (UTC-05:00)"),
        ),
        (
            datetime(1971, 12, 1, 12, tzinfo=UTC),
            "Africa/Monrovia",
            ("1971-12-01 11:15:30 (UTC-00:44:30)", "1971-12-01 12:15:30 (UTC-00:44:30)"),
        ),
    ],
)
def test_the_actual_time_order_and_local_offsets_are_preserved(
    received,
    zone,
    expected,
    settings,
    drafted,
    signer,
    viewer_signer,
    accessioner,
    recipient,
    place,
):
    settings.TIME_ZONE = zone
    place(BEFORE)
    for at in (received + timedelta(hours=1), received):
        calls.record_call(**recording(accessioner, drafted, recipient, occurred_at=at))
    issue = sign(signer, drafted)
    settings.TIME_ZONE = "UTC"
    section = selectors.version_content(viewer_signer, issue.number)["call_log"]
    entries = content.display_call_log(section)["entries"]
    assert tuple(entry["occurred_display"] for entry in entries) == expected


def test_a_failed_release_keeps_the_private_draft_and_its_exact_review(
    signer, drafted, viewer_signer, accessioner, recipient, place, monkeypatch, identified
):
    place(AFTER)
    first = sign(signer, drafted)
    calls.record_call(**recording(accessioner, drafted, recipient))
    changes = opened(viewer_signer, drafted, first)
    changes["values"] = [
        ("collected_on", (drafted.collected_on - timedelta(days=1)).isoformat()),
        ("collected_time", "08:30"),
        ("family_name", "Zzcorrected"),
    ]
    with signed_in(viewer_signer):
        head = amendments.save_amendment(**changes)
        assert head.has_identity and head.correct_call_log
        assert head.collection_zone and head.collection_instant
        preview = review(viewer_signer, drafted, first)
    prior = archive(ReportVersion, ReportFile, AmendmentRevision, SignOff, Notice, AuditEvent)

    def fail(**event):
        assert event["action"] == services.AMENDMENT_ACTION
        raise RuntimeError("Example audit failure.")

    with monkeypatch.context() as patch:
        patch.setattr(services, "record_event", fail)
        with pytest.raises(RuntimeError, match="audit failure"):
            amendment(viewer_signer, drafted, first, seen=preview.seen)
    assert archive(*prior) == prior
    with signed_in(viewer_signer):
        assert review(viewer_signer, drafted, first) == preview
    issued = amendment(viewer_signer, drafted, first, seen=preview.seen)
    frozen = selectors.version_content(viewer_signer, issued.number)
    assert frozen["patient"]["family_name"] == "Zzcorrected"
    assert frozen["case"]["collected_time"] == "08:30:00"
    assert content.display_call_log(frozen["call_log"]) == preview.call_log


@pytest.mark.parametrize("kind", KINDS)
def test_new_issues_cannot_precede_any_entry_even_an_unprinted_one(
    kind, drafted, signer, accessioner, recipient, monkeypatch
):
    preview, issue = proposal(kind, signer, drafted)
    call = calls.record_call(**recording(accessioner, drafted, recipient))
    void = calls.void_call(**voiding(accessioner, call))
    seen = preview().seen
    before = archive(ReportVersion, ReportFile, SignOff, AuditEvent)
    monkeypatch.setattr(services, "_database_clock", lambda: void.recorded_at - STEP)
    with pytest.raises(ValidationError, match="call log") as exc:
        issue(seen)
    assert exc.value.code == "clock" and archive(*before) == before
    monkeypatch.setattr(services, "_database_clock", lambda: void.recorded_at)
    assert issue(seen).signed_at == void.recorded_at


def test_only_the_effective_six_fields_read_by_eligible_staff_leave_the_case(
    signer,
    drafted,
    viewer_signer,
    assistant,
    make_user,
    billing,
    clinic,
    recipient,
    accessioner,
    place,
    settings,
    identified,
    monkeypatch,
):
    settings.TIME_ZONE = "Asia/Kathmandu"
    place(AFTER)
    assert "call_log" not in content.build(drafted.pk)
    for account, name in ((signer, "Zzreader"), (accessioner, "Qqrecorder")):
        account.last_name = name
        account.save(update_fields=["last_name"])
    flag = calls.raise_finding(**raising(signer, drafted))
    speaker = make_user("example-speaker@example.invalid", "billing")
    hidden = person(clinic, "example-desk@example.invalid")
    linked = calls.record_call(
        **recording(accessioner, drafted, hidden, flag=flag, speaker_id=speaker.pk, read_back=True)
    )
    early = calls.record_call(
        **recording(accessioner, drafted, recipient, message="Mistaken text.")
    )
    tie = calls.record_call(**recording(accessioner, drafted, recipient, message="Another call."))
    changed = calls.record_call(
        **recording(
            accessioner,
            drafted,
            recipient,
            prior=early,
            method="in_person",
            speaker_id=signer.pk,
            message="Corrected wording.",
        )
    )
    with pytest.raises(PermissionDenied):
        selectors.preview_content(billing, drafted.pk)
    with monkeypatch.context() as patch:
        patch.setattr(
            call_selectors, "printable_calls", lambda *_: pytest.fail("Unauthorized call read")
        )
        assert "call_log" not in selectors.preview_content(assistant, drafted.pk).content

    seen = selectors.preview_content(signer, drafted.pk)
    assert seen.content["patient"]["family_name"] is None
    assert seen == selectors.preview_content(signer, drafted.pk)
    assert changed.message not in repr(seen) and recipient.name not in repr(seen)
    section = seen.content["call_log"]
    assert [entry["speaker_name"] for entry in section["entries"]] == [
        "Zzreader",
        "Qqrecorder",
        "Laboratory staff member",
    ]
    assert section == {
        "placement": AFTER,
        "entries": [
            {
                "occurred_at": content.local_instant(call.occurred_at),
                "method": call.method,
                "speaker_name": call.speaker_name if call != linked else "Laboratory staff member",
                "recipient_name": recipient.name if call != linked else "Client representative",
                "message": call.message,
                "read_back": call.read_back,
            }
            for call in (changed, tie, linked)
        ],
    }
    assert section["entries"][-1]["occurred_at"].endswith("+05:45")
    for private in (
        speaker.username,
        hidden.name,
        recipient.email,
        REASON,
        DESCRIPTION,
        early.message,
        identified.family_name,
    ):
        assert private not in json.dumps(section) and private not in seen.seen
    issued = sign(signer, drafted, seen=seen.seen)
    with pytest.raises(PermissionDenied):
        selectors.version_content(signer, issued.number)
    settings.TIME_ZONE = "UTC"
    frozen = selectors.version_content(viewer_signer, issued.number)
    assert frozen["call_log"] == section
    display = content.display_call_log(frozen["call_log"])
    assert display["placement_label"] == "After diagnoses"
    assert display["entries"][0]["method_label"] == "In person"
    assert display["entries"][0]["read_back_label"] == "No"
    assert display["entries"][-1]["read_back_label"] == "Yes"
    assert display["entries"][-1]["occurred_display"].endswith("(UTC+05:45)")
    event = AuditEvent.objects.get(action=services.AUDIT_ACTION)
    for value in (changed.message, recipient.name, MESSAGE):
        assert value not in str(event.after) and value not in SignOff.objects.get().content


@pytest.mark.parametrize("patient_move", [True, False], ids=["patient", "site"])
def test_a_return_to_an_earlier_route_cannot_restore_its_calls_to_a_release(
    patient_move,
    drafted,
    signer,
    viewer_signer,
    supervisor,
    patient,
    other_patient,
    clinic_site,
    accessioner,
    recipient,
    place,
):
    place(BEFORE)
    old = calls.record_call(**recording(accessioner, drafted, recipient, message="Earlier route."))
    stale = selectors.preview_content(signer, drafted.pk)
    assert stale.content["call_log"]["entries"][0]["message"] == old.message
    if patient_move:
        move(supervisor, drafted, patient, other_patient)
        move(supervisor, drafted, other_patient, patient)
    else:
        correct(supervisor, drafted, details={"site": clinic_site.pk})
        correct(supervisor, drafted, details={"site": None})
    with pytest.raises(ValidationError):
        sign(signer, drafted, seen=stale.seen)
    assert "call_log" not in selectors.preview_content(signer, drafted.pk).content
    latest = calls.record_call(**recording(accessioner, drafted, recipient))
    first = sign(signer, drafted)
    rows = selectors.version_content(viewer_signer, first.number)["call_log"]["entries"]
    assert [item["message"] for item in rows] == [latest.message]


def test_review_identifies_log_removal_on_an_ordinary_correction_to_an_addendum(
    signer, drafted, viewer_signer, accessioner, place, recipient
):
    first = sign(signer, drafted)
    place(AFTER)
    calls.record_call(**recording(accessioner, drafted, recipient))
    target = addendum(signer, drafted, first)
    place(OFF)
    saved(signer, drafted, target)
    preview = review(signer, drafted, target)
    assert preview.target_has_call_log is True and preview.call_log is None
    assert not preview.correct_call_log and preview.changes == ("Site (A)",)
    issued = amendment(signer, drafted, target, seen=preview.seen)
    assert "call_log" not in selectors.version_content(viewer_signer, issued.number)
    assert "call_log" in selectors.version_content(viewer_signer, target.number)


def test_a_mixed_chain_uses_the_latest_findings_but_only_the_targets_added_text(
    signer, drafted, viewer_signer, accessioner, place, recipient, make_user
):
    place(AFTER)
    first_call = calls.record_call(**recording(accessioner, drafted, recipient))
    first = sign(signer, drafted)
    first_file = selectors.version_pdf(viewer_signer, first.number)
    change = calls.record_call(
        **recording(accessioner, drafted, recipient, prior=first_call, message="New wording.")
    )
    place(BEFORE)
    preview = services.preview_addendum(signer, drafted.pk, first.pk, text="Added statement.")
    second = addendum(signer, drafted, first, seen=preview.seen, text=preview.text)
    calls.void_call(**voiding(accessioner, change))
    third = amendment(signer, drafted, first)

    def body(issue):
        return selectors.version_content(viewer_signer, issue.number)

    assert body(first)["call_log"]["entries"][0]["message"] == first_call.message
    assert body(second)["call_log"]["entries"][0]["message"] == change.message
    assert preview.call_log == content.display_call_log(body(second)["call_log"])
    assert preview.call_log["placement"] == BEFORE
    assert "call_log" not in body(third)
    # This corrects a log on the target even though the shared source has no log.
    options = opened(signer, drafted, second)
    revision = amendments.save_amendment(**options)
    assert revision.source_id == third.pk and revision.correct_call_log
    assert revision.amendment_values == {} and revision.changes == [PRINTED_CALL_LOG]
    author = amendments.amendment_editor(signer, drafted.pk, second.pk)
    assert author.correct_call_log and author.values == {}
    proposed = review(signer, drafted, second)
    assert proposed.correct_call_log and proposed.call_log is None
    # Only placement remains live for this laboratory. A later address
    # change neither updates the frozen address nor invalidates this review.
    manager = make_user("address-manager", "admin")
    save_identity(actor=manager, values={"address_line1": "6 Example Crescent"})
    assert review(signer, drafted, second) == proposed
    fourth = amendment(signer, drafted, second, seen=proposed.seen)
    assert "call_log" not in body(fourth)
    assert body(fourth)["laboratory"] == body(first)["laboratory"]
    assert body(fourth)["amendment"]["changes"] == [PRINTED_CALL_LOG]
    latest = calls.record_call(**recording(accessioner, drafted, recipient, message="New contact."))
    amendments.save_amendment(
        **(opened(signer, drafted, fourth) | {"values": [("comment:B", "New comment.")]})
    )
    newer = review(signer, drafted, fourth)
    assert newer.target_has_call_log is False
    assert newer.changes == ("Comment (B)", PRINTED_CALL_LOG)
    fifth = amendment(signer, drafted, fourth, seen=newer.seen)
    assert newer.call_log == content.display_call_log(body(fifth)["call_log"])
    assert newer.call_log["entries"][0]["message"] == latest.message
    assert body(fourth)["amendment"]["preserved"] == body(fifth)["amendment"]["preserved"]
    assert body(fifth)["amendment"]["preserved"]["text"] == preview.text
    place(OFF)
    sixth = addendum(signer, drafted, fifth)
    assert "call_log" not in body(sixth)
    assert body(sixth)["diagnoses"][1]["comment"] == "New comment."
    for current in (fourth, fifth, sixth):
        assert body(current)["parts"][0]["site"] == "Updated site"
    assert first_file == selectors.version_pdf(viewer_signer, first.number)
    assert selectors.version_content(viewer_signer, first.number)["call_log"]["placement"] == AFTER


def test_explicit_choice_enforces_a_real_difference_at_save_preview_and_signature(
    signer, drafted, accessioner, recipient, place, settings, monkeypatch
):
    place(AFTER)
    first_call = calls.record_call(**recording(accessioner, drafted, recipient))
    first = sign(signer, drafted)
    options = opened(signer, drafted, first)
    place(BEFORE)
    settings.TIME_ZONE = "Asia/Kathmandu"
    for value in (False, True, "on", 1, None):
        with pytest.raises(ValidationError) as refusal:
            amendments.save_amendment(**(options | {"correct_call_log": value}))
        if type(value) is bool:
            assert refusal.value.code == "no_changes"
        else:
            assert set(refusal.value.message_dict) == {"correct_call_log"}
    correction = calls.record_call(
        **recording(accessioner, drafted, recipient, prior=first_call, read_back=True)
    )
    with pytest.raises(ValidationError) as unselected:
        amendments.save_amendment(**(options | {"correct_call_log": False}))
    assert unselected.value.code == "no_changes"
    with monkeypatch.context() as patch:
        patch.setattr(services, "_database_clock", lambda: correction.recorded_at - STEP)
        with pytest.raises(ValidationError, match="call log") as early:
            amendments.save_amendment(**options)
        assert early.value.code == "clock"
    saved_change = amendments.save_amendment(**options)
    with pytest.raises(ValidationError, match="already saved"):
        amendments.save_amendment(**(options | {"expected_revision": saved_change.revision}))
    shown = review(signer, drafted, first)
    assert shown.call_log["entries"][0]["read_back"] is True
    calls.record_call(**recording(accessioner, drafted, recipient, prior=correction))
    with pytest.raises(ValidationError) as stale:
        amendment(signer, drafted, first, seen=shown.seen)
    assert stale.value.code == "changed"
    with pytest.raises(ValidationError) as empty:
        review(signer, drafted, first)
    assert empty.value.code == "no_changes"
    assert ReportVersion.objects.count() == 1 and AmendmentRevision.objects.count() == 2


@pytest.mark.usefixtures("locmem")
def test_portal_scope_and_notices_do_not_gain_a_live_log(
    signer,
    drafted,
    accessioner,
    recipient,
    clinic,
    clinic_site,
    other_clinic,
    place,
    mailoutbox,
    django_capture_on_commit_callbacks,
):
    place(BEFORE)
    eligible = reader(clinic, "ordering-account")
    others = (reader(clinic, "site-only-account", clinic_site), reader(other_clinic, "outside"))
    calls.record_call(**recording(accessioner, drafted, recipient))
    with django_capture_on_commit_callbacks(execute=True):
        first = sign(signer, drafted)
        second = addendum(signer, drafted, first)
        third = amendment(signer, drafted, second)
    assert len(mailoutbox) == Notice.objects.count() == 3
    for notice in Notice.objects.all():
        assert notice.data == {} and notice.reference == drafted.number
    for mail in mailoutbox:
        assert not mail.attachments and mail.to == [eligible.email]
        assert drafted.number in mail.body
        for value in (MESSAGE, recipient.name, recipient.email, accessioner.username):
            assert value not in mail.subject + mail.body
    for issue in (first, second, third):
        pk, file = selectors.portal_pdf(eligible, issue.number)
        assert pk == issue.pk and file == bytes(ReportFile.objects.with_pdf().get(pk=pk).pdf)
        for account in others:
            with pytest.raises(ReportVersion.DoesNotExist):
                selectors.portal_pdf(account, issue.number)
    PortalAccess.objects.filter(user=eligible).update(ends_at=timezone.now() - timedelta(days=1))
    with pytest.raises(ReportVersion.DoesNotExist):
        selectors.portal_pdf(eligible, third.number)
