"""Current consultation reviews, draft evidence and original issue on synthetic records."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from core import signoffs
from core.models import AuditEvent, SignOff
from intraoperative import reporting
from intraoperative import selectors as operative
from intraoperative import services as ledger
from intraoperative.models import Kind, Outcome
from intraoperative.tests.factories import conversation, correlation, receipt, result
from jobs.models import Notice
from reports import calls, content, seen, selectors, services
from reports.models import Report, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import part_ids, seen_by, sign
from reports.tests.test_call_history import voiding
from reports.tests.test_report_call_log import AFTER, BEFORE, OFF
from reports.tests.test_report_call_log import place as place
from signout.diagnosis import remove_diagnosis, review_evidence, save_diagnosis
from signout.models import Diagnosis
from signout.services import assign_case

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

REASON = "Correct the synthetic consultation."
PRELIMINARY = "Example preliminary record.\nSecond line."
STEP = timedelta(microseconds=1)


def no_issue():
    assert not any(
        model.objects.exists() for model in (Report, ReportFile, ReportVersion, SignOff, Notice)
    )
    assert not AuditEvent.objects.filter(action=services.AUDIT_ACTION).exists()


def void(actor, row):
    case_id = row.entry.case_id
    return ledger.void(
        actor=actor,
        case_id=case_id,
        entry_id=row.entry_id,
        reason=REASON,
        seen=operative.review(actor, case_id, "void", row.entry_id).seen,
    )


def pending(signer, case):
    assert reporting.PENDING in selectors.signing_blockers(signer, case.pk)
    preview = selectors.preview_content(signer, case.pk)
    assert reporting.PENDING in preview.blockers
    with pytest.raises(ValidationError) as failure:
        sign(signer, case, seen=preview.seen)
    assert failure.value.code == "intraoperative"
    no_issue()


@pytest.mark.parametrize("placement", (OFF, BEFORE, AFTER))
def test_shared_review_and_separate_printed_call_log(
    drafted, signer, billing, assistant, viewer_signer, placement, place, settings
):
    settings.TIME_ZONE = "Asia/Kathmandu"
    if placement != OFF:
        place(placement)
    signer.first_name = "Jordan"
    signer.last_name = "Example"
    signer.save()
    arrived = receipt(signer, drafted)
    pending(signer, drafted)
    call = conversation(signer, drafted, occurred_at=arrived.received_at + STEP, read_back=True)
    report = result(signer, arrived, preliminary=PRELIMINARY, call_id=call.pk)
    pending(signer, drafted)
    reviewed = correlation(signer, report)
    signer.last_name = "Renamed"
    signer.save()
    expected = {
        "format": "pl.intraoperative/1",
        "entries": [
            {
                "number": 1,
                "designator": "A",
                "kind": "gross",
                "materials": [],
                "received_at": content.local_instant(arrived.received_at),
                "reported_at": content.local_instant(call.occurred_at),
                "call_sequence": call.sequence,
                "speaker_name": "Jordan Example",
                "preliminary": PRELIMINARY,
                "deferred": False,
                "outcome": "agreement",
                "reviewed_at": content.local_instant(reviewed.recorded_at),
                "reviewer": "Jordan Example",
            }
        ],
    }
    preview = selectors.preview_content(signer, drafted.pk)
    assert not preview.blockers and preview.content["intraoperative"] == expected
    assert expected["entries"][0]["received_at"].endswith("+05:45")
    assert preview.content["patient"]["family_name"] is None
    assert call.message not in str(expected) and call.recipient_name not in str(expected)
    with pytest.raises(PermissionDenied):
        selectors.preview_content(billing, drafted.pk)
    limited = selectors.preview_content(assistant, drafted.pk)
    assert limited.content["intraoperative"] == expected and "call_log" not in limited.content
    assert limited.blockers
    if placement == OFF:
        assert "call_log" not in preview.content
    else:
        assert preview.content["call_log"]["placement"] == placement
        assert preview.content["call_log"]["entries"][0]["read_back"] is True
    original = sign(signer, drafted, seen=preview.seen)
    first = selectors.version_content(viewer_signer, original.number)
    assert seen.read(preview.seen).content == content.seen_claim(first)
    assert first["signature"]["signer"]["name"] == "Jordan Renamed"
    with pytest.raises(PermissionDenied):
        selectors.version_content(signer, original.number)
    settings.TIME_ZONE = "UTC"
    added = addendum(viewer_signer, drafted, original)
    corrected = amendment(signer, drafted, added)
    for version in (original, added, corrected):
        body = selectors.version_content(viewer_signer, version.number)
        assert body["intraoperative"] == expected
        off = SignOff.objects.get(record_id=version.pk, record_type=services.RECORD_TYPE)
        assert signoffs.intact(off)
        assert signoffs.signed(off)["record"]["content_sha256"] == content.checksum(
            content.canonical(body)
        )
    events = AuditEvent.objects.filter(action__startswith="report.").values()
    assert PRELIMINARY not in str((list(events), list(Notice.objects.values()), preview.seen))


def test_repeated_part_grouped_review_and_void_number_gap(assigned, signer, viewer_signer):
    first = receipt(signer, assigned, kind=Kind.FROZEN)
    void(signer, receipt(signer, assigned))
    third = receipt(signer, assigned)
    fourth = receipt(signer, assigned, part=part_ids(assigned)[1])
    save_diagnosis(
        actor=signer,
        case_id=assigned.pk,
        parts=part_ids(assigned),
        text="Grouped example.",
        expected_review=review_evidence(signer, assigned.pk),
    )
    for row, decision in (
        (first, Outcome.DEFERRED),
        (third, Outcome.MINOR),
        (fourth, Outcome.MAJOR),
    ):
        reported = result(signer, row, deferred=row == first)
        correlation(signer, reported, outcome=decision)
    version = sign(signer, assigned)
    body = selectors.version_content(viewer_signer, version.number)
    rows = body["intraoperative"]["entries"]
    assert [(r["number"], r["designator"], r["outcome"]) for r in rows] == [
        (1, "A", "deferred"),
        (3, "A", "minor"),
        (4, "B", "major"),
    ]
    assert rows[0]["deferred"] and not rows[0]["materials"]
    assert rows[0]["speaker_name"] == rows[0]["reviewer"] == "Laboratory staff member"
    assert body["diagnoses"][0]["parts"] == ["A", "B"]


def test_current_frozen_block_and_slide_are_the_numbered_local_selection(
    slide_case, signer, viewer_signer
):
    case, slide = slide_case
    row = receipt(signer, case, kind=Kind.FROZEN)
    correlation(signer, result(signer, row, block_ids=[slide.block_id], slide_ids=[slide.pk]))
    issued = sign(signer, case)
    body = selectors.version_content(viewer_signer, issued.number)
    assert body["intraoperative"]["entries"][0]["materials"] == [
        {"identifier": "A1", "status": "Active"},
        {"identifier": "A1-1", "status": "Active"},
    ]
    reporting.check_document(body, case.pk)


def test_a_void_ends_the_gate_but_expires_an_earlier_claim(drafted, signer, viewer_signer):
    first = selectors.preview_content(signer, drafted.pk)
    void(signer, receipt(signer, drafted))
    now = selectors.preview_content(signer, drafted.pk)
    assert first.content == now.content and first.seen != now.seen and not now.blockers
    with pytest.raises(ValidationError) as failure:
        sign(signer, drafted, seen=first.seen)
    assert failure.value.code == "changed"
    version = sign(signer, drafted, seen=now.seen)
    assert "intraoperative" not in selectors.version_content(viewer_signer, version.number)


def test_edit_and_removal_require_exact_review_then_renew_correlation(
    drafted, signer, viewer_signer
):
    draft = Diagnosis.objects.filter(case=drafted).order_by("pk").first()
    options = dict(actor=signer, case_id=drafted.pk, diagnosis_id=draft.pk, expected_revision=1)
    arrived = receipt(signer, drafted)
    edit = review_evidence(signer, drafted.pk, draft.pk)
    remove = review_evidence(signer, drafted.pk, draft.pk, removing=True)
    reported = result(signer, arrived)
    correlation(signer, reported)
    earlier = seen_by(signer, drafted)
    with pytest.raises(PermissionDenied):
        review_evidence(viewer_signer, drafted.pk, draft.pk)
    with pytest.raises(ValidationError) as error:
        remove_diagnosis(**options, expected_review=remove)
    assert error.value.code == "stale"
    for stale in (None, edit, remove):
        with pytest.raises(ValidationError) as error:
            save_diagnosis(
                **options, parts=part_ids(drafted)[:1], text="Changed.", expected_review=stale
            )
        assert error.value.code == "stale"
    for value in ("Changed.", draft.text):
        current = save_diagnosis(
            **options,
            parts=part_ids(drafted)[:1],
            text=value,
            comment=draft.comment,
            microscopic=draft.microscopic,
            expected_review=review_evidence(signer, drafted.pk, draft.pk),
        )
        options["expected_revision"] = current.revision
    pending(signer, drafted)
    correlation(signer, reported, reason=REASON)
    with pytest.raises(ValidationError) as error:
        sign(signer, drafted, seen=earlier)
    assert error.value.code == "changed"
    sign(signer, drafted)


def test_call_void_and_reassignment_need_a_new_review(drafted, signer, supervisor, viewer_signer):
    arrived = receipt(signer, drafted)
    reported = result(signer, arrived)
    correlation(signer, reported)
    calls.void_call(**voiding(signer, reported.call))
    pending(signer, drafted)
    relinked = result(signer, arrived, reason=REASON)
    pending(signer, drafted)
    correlation(signer, relinked, reason=REASON)
    for owner in (viewer_signer, signer):
        assign_case(
            actor=supervisor,
            case_id=drafted.pk,
            pathologist=owner.pk,
            seen=drafted.assignments.get(replaced_by=None).pk,
            reason=REASON,
        )
        pending(owner, drafted)
    correlation(signer, relinked, reason=REASON)
    sign(signer, drafted)


def test_clock_and_write_failure_roll_back_the_whole_issue(drafted, signer, monkeypatch):
    review = correlation(signer, result(signer, receipt(signer, drafted)))
    with monkeypatch.context() as patch:
        patch.setattr(services, "_database_clock", lambda: review.recorded_at - STEP)
        with pytest.raises(ValidationError) as error:
            sign(signer, drafted)
        assert error.value.code == "clock"
    no_issue()
    with monkeypatch.context() as patch:
        original = content.signed

        def changed(*args, **kwargs):
            document = original(*args, **kwargs)
            document["intraoperative"]["entries"][0]["outcome"] = "major"
            return document

        patch.setattr(content, "signed", changed)
        with pytest.raises(ValidationError) as error:
            sign(signer, drafted)
        assert error.value.code == "refused"
    no_issue()
    sign(signer, drafted)
