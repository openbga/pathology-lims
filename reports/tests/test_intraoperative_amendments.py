"""An explicit, attributed correction renews every affected consultation."""

from datetime import datetime, timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from core import signoffs
from core.models import AuditEvent, SignOff
from intraoperative.models import Correlation, Kind, Receipt, Result
from intraoperative.tests.factories import conversation, correlation, receipt, result
from reports import amendments, calls, content, intraoperative_fields, selectors
from reports.models import AmendmentRevision, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import part_ids, sign
from reports.tests.test_amendment_database import raw_issue
from reports.tests.test_amendment_release import opening, review
from reports.tests.test_call_history import voiding
from reports.tests.test_cytology_database import changed
from reports.tests.test_intraoperative_release import PRELIMINARY, REASON
from reports.tests.test_review_round1_storage import archive
from signout.diagnosis import save_diagnosis

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

FIRST = "intraoperative:1:"
WORDING = FIRST + "preliminary"
DEFERRED = FIRST + "deferred"
CALL = FIRST + "call"
OUTCOME = FIRST + "outcome"
REVISED = "Revised example.\nAnother line."
ROW = ("intraoperative", "entries", 0)


@pytest.fixture
def original(signer, drafted):
    arrived = receipt(signer, drafted)
    report = result(signer, arrived, preliminary=PRELIMINARY)
    correlation(signer, report)
    return sign(signer, drafted)


def entry(user, version):
    return selectors.version_content(user, version.number)["intraoperative"]["entries"][0]


def test_correction_attribution_follows_the_latest_shared_source(
    drafted, original, signer, viewer_signer, billing, settings
):
    before = archive(Receipt, Result, Correlation)
    original_body = selectors.version_content(viewer_signer, original.number)
    original_pdf = selectors.version_pdf(viewer_signer, original.number)[1]
    added = addendum(signer, drafted, original, text="Preserved example addition.")
    with pytest.raises(PermissionDenied):
        amendments.open_amendment(**opening(billing, drafted, original))
    viewer_signer.first_name = "Jordan"
    viewer_signer.last_name = "Example"
    viewer_signer.save()
    settings.TIME_ZONE = "America/New_York"
    selected = [(WORDING, REVISED), (DEFERRED, "yes"), (OUTCOME, "agreement")]
    correction = amendment(viewer_signer, drafted, added, values=selected, reason=REASON)
    signed = selectors.version_content(viewer_signer, correction.number)
    assert signed["amendment"]["changes"] == [
        "Preliminary diagnosis (consultation 1, part A)",
        "Preliminary deferral (consultation 1, part A)",
        "Correlation (consultation 1, part A)",
    ]
    assert signed["amendment"]["preserved"]["text"] == "Preserved example addition."
    assert signed["amendment"]["reason"] == REASON
    corrected = entry(viewer_signer, original) | {
        "preliminary": REVISED,
        "deferred": True,
        "corrected_in": correction.number,
        "recorder": "Jordan Example",
        "recorded_at": content.local_instant(correction.signed_at),
    }
    assert entry(viewer_signer, correction) == corrected
    assert corrected["recorded_at"] == signed["signature"]["signed_at"]
    assert datetime.fromisoformat(corrected["recorded_at"]) == correction.signed_at
    settings.TIME_ZONE = "Asia/Kathmandu"
    viewer_signer.last_name = "Renamed"
    viewer_signer.save()
    second = addendum(signer, drafted, original)
    unrelated = amendment(signer, drafted, second, values=[("diagnosis:B", "Another example.")])
    for version in (second, unrelated):
        assert entry(viewer_signer, version) == corrected
    replacement = amendment(signer, drafted, original, values=[(OUTCOME, "major")])
    assert entry(viewer_signer, replacement) == corrected | {
        "corrected_in": replacement.number,
        "recorder": "Laboratory staff member",
        "recorded_at": content.local_instant(replacement.signed_at),
        "outcome": "major",
    }
    assert archive(*before) == before
    assert selectors.version_content(viewer_signer, original.number) == original_body
    assert selectors.version_pdf(viewer_signer, original.number)[1] == original_pdf
    assert all(signoffs.intact(off) for off in SignOff.objects.all())
    assert REVISED not in str(
        list(AuditEvent.objects.filter(action__startswith="report.").values())
    )


@pytest.mark.parametrize("leaf", ["diagnosis", "comment"])
def test_grouped_change_requires_explicit_outcomes_for_all_entries(
    assigned, signer, viewer_signer, leaf
):
    parts = part_ids(assigned)
    save_diagnosis(actor=signer, case_id=assigned.pk, parts=parts, text="Example group.")
    for part in (*parts, parts[0]):
        correlation(signer, result(signer, receipt(signer, assigned, part=part)))
    first = sign(signer, assigned)
    values = [(f"{leaf}:A,B", REVISED)]
    for number in range(1, 4):
        key = f"intraoperative:{number}:outcome"
        with pytest.raises(ValidationError) as failure:
            saved(viewer_signer, assigned, first, values=values)
        assert failure.value.message_dict == {key: [intraoperative_fields.RENEW]}
        values.append((key, "agreement" if number == 2 else "minor"))
    renewed = amendment(viewer_signer, assigned, first, values=values)
    body = selectors.version_content(viewer_signer, renewed.number)
    assert body["diagnoses"][0][leaf] == REVISED
    rows = body["intraoperative"]["entries"]
    assert [row["outcome"] for row in rows] == ["minor", "agreement", "minor"]
    assert {row["corrected_in"] for row in rows} == {renewed.number}


def test_no_unconfirmed_retargeting_or_arbitrary_frozen_changes(drafted, original, viewer_signer):
    for values in (
        [(WORDING, REVISED)],
        [(DEFERRED, "yes")],
        [(CALL, "1")],
        [(OUTCOME, "agreement")],
        [(OUTCOME, "other")],
        [(OUTCOME, True)],
        [(WORDING, ""), (OUTCOME, "minor")],
        [(DEFERRED, "True"), (OUTCOME, "minor")],
        [(WORDING, "a" * 4001), (OUTCOME, "minor")],
        [(OUTCOME, "minor"), (OUTCOME, "major")],
        [(FIRST + "kind", "frozen")],
        [(FIRST + "materials", "A1")],
        [(FIRST + "received_at", "new")],
        [(FIRST + "reported_at", "new")],
        [(FIRST + "reviewer", "new")],
        [("intraoperative:2:outcome", "major")],
    ):
        with pytest.raises(ValidationError):
            saved(viewer_signer, drafted, original, values=values)
    assert AmendmentRevision.objects.count() == 1


def test_corrected_log_is_independent_until_explicit_reselection(
    drafted, original, signer, viewer_signer, supervisor, settings
):
    settings.TIME_ZONE = "Asia/Kathmandu"
    prior = Result.objects.get().call
    before = entry(viewer_signer, original)
    corrected = conversation(
        signer,
        drafted,
        supersedes_id=prior.pk,
        reason=REASON,
        message="Updated example.",
        occurred_at=prior.occurred_at + timedelta(microseconds=67),
    )
    later = addendum(viewer_signer, drafted, original)
    assert entry(viewer_signer, later) == before
    unrelated = amendment(viewer_signer, drafted, later)
    assert entry(viewer_signer, unrelated) == before
    invalid = conversation(signer, drafted, speaker_id=supervisor.pk)
    for selection in ([], [(CALL, str(prior.sequence))], [(CALL, str(invalid.sequence))]):
        with pytest.raises(ValidationError) as stale:
            saved(signer, drafted, original, values=selection + [(OUTCOME, "minor")])
        assert CALL in stale.value.message_dict
    edit = amendments.amendment_editor(signer, drafted.pk, original.pk)
    fields = {field.key: field for field in edit.fields if field.intraoperative}
    assert list(fields) == [WORDING, DEFERRED, CALL, OUTCOME]
    assert all(field.required for field in fields.values())
    available = dict(fields[CALL].choices)
    assert set(available) == {str(corrected.sequence)}
    assert "UTC+05:45" in available[str(corrected.sequence)]
    assert corrected.recipient_name not in str(fields) and corrected.message not in str(fields)
    assert PRELIMINARY not in str(fields)
    version = amendment(
        signer, drafted, original, values=[(CALL, str(corrected.sequence)), (OUTCOME, "agreement")]
    )
    row = entry(viewer_signer, version)
    assert row["reported_at"] == content.local_instant(corrected.occurred_at)
    assert row["received_at"] == before["received_at"]
    assert row["call_sequence"] == corrected.sequence and row["corrected_in"] == version.number
    assert entry(viewer_signer, original) == before
    assert Result.objects.get().call_id == prior.pk


def test_selected_communication_must_still_be_available_at_issue(
    drafted, original, signer, viewer_signer
):
    other = conversation(signer, drafted)
    choice = [(CALL, str(other.sequence)), (OUTCOME, "major")]
    saved(viewer_signer, drafted, original, values=choice)
    shown = review(viewer_signer, drafted, original)
    calls.void_call(**voiding(signer, other))
    editor = amendments.amendment_editor(viewer_signer, drafted.pk, original.pk)
    assert editor.unavailable_findings == ("Communication (consultation 1, part A)",)
    with pytest.raises(ValidationError):
        amendment(viewer_signer, drafted, original, seen=shown.seen)
    assert ReportVersion.objects.count() == 1


@pytest.mark.parametrize("name", ["", "example-staff@example.invalid"])
def test_changed_speaker_and_signer_keep_private_names_out_of_the_section(
    original, drafted, signer, viewer_signer, name
):
    viewer_signer.first_name = name
    viewer_signer.save()
    new = conversation(viewer_signer, drafted)
    amended = amendment(
        viewer_signer, drafted, original, values=[(CALL, str(new.sequence)), (OUTCOME, "major")]
    )
    version = selectors.version_content(viewer_signer, amended.number)
    assert version["signature"]["signer"]["name"] == signoffs.name_of(viewer_signer)
    row = version["intraoperative"]["entries"][0]
    assert row["speaker_name"] == row["recorder"] == "Laboratory staff member"
    assert signoffs.name_of(viewer_signer) not in str(row)
    viewer_signer.first_name = "New name"
    viewer_signer.save()
    later = addendum(signer, drafted, amended)
    assert entry(viewer_signer, later) == row


def test_no_material_deferral_cannot_be_removed(drafted, signer):
    row = receipt(signer, drafted, kind=Kind.TOUCH)
    correlation(signer, result(signer, row, deferred=True), outcome="deferred")
    target = sign(signer, drafted)
    with pytest.raises(ValidationError):
        saved(signer, drafted, target, values=[(DEFERRED, "no"), (OUTCOME, "agreement")])
    editor = amendments.amendment_editor(signer, drafted.pk, target.pk)
    assert DEFERRED not in {field.key for field in editor.fields}


def test_sql_requires_a_fresh_correlation_at_save_and_the_exact_correction_at_issue(
    drafted, original, signer, viewer_signer, monkeypatch, settings
):
    settings.TIME_ZONE = "Asia/Kathmandu"
    values = [("diagnosis:A", REVISED), (OUTCOME, "minor")]
    head = saved(viewer_signer, drafted, original, values=values)
    row = AmendmentRevision.objects.values().get(pk=head.pk)
    del row["id"]
    row.update(revision=head.revision + 1, reason="Another example.")
    for drop in (True, False):
        for invalid in (None, "unsupported", 1):
            proposal = dict(values)
            if invalid is None:
                del proposal[OUTCOME]
            else:
                proposal[OUTCOME] = invalid
            with pytest.raises(IntegrityError), transaction.atomic():
                AmendmentRevision.objects.create(
                    **(
                        row
                        | {
                            "amendment_values": proposal,
                            "changes": head.changes[:1] if drop else head.changes,
                        }
                    )
                )
    preview = review(viewer_signer, drafted, original)
    with monkeypatch.context() as patch:
        signed = content.signed
        captured = []

        def stop(*args, **kwargs):
            captured.append(signed(*args, **kwargs))
            raise RuntimeError("Capture the proposed issue")

        patch.setattr(content, "signed", stop)
        with pytest.raises(RuntimeError, match="Capture"):
            amendment(viewer_signer, drafted, original, seen=preview.seen)
    body = captured[0]
    at = datetime.fromisoformat(body["signature"]["signed_at"])
    assert at.utcoffset() == timedelta(hours=5, minutes=45)
    same_instant = content.iso_instant(at)
    assert datetime.fromisoformat(same_instant) == at
    for path, value in (
        ((*ROW, "corrected_in"), original.number),
        ((*ROW, "recorded_at"), None),
        ((*ROW, "recorded_at"), same_instant),
        ((*ROW, "recorded_at"), content.local_instant(at + timedelta(microseconds=1))),
        ((*ROW, "recorder"), "Another example"),
        ((*ROW, "recorder"), viewer_signer.username),
        ((*ROW, "reviewer"), "Another example"),
        ((*ROW, "outcome"), "major"),
        ((*ROW, "received_at"), None),
        ((*ROW, "preliminary"), REVISED),
        ((*ROW, "number"), 1.0),
        (("diagnoses", 0, "diagnosis"), "Incorrect"),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_issue(
                head,
                viewer_signer,
                document=changed(body, path, value),
                at=at,
            )
    assert ReportVersion.objects.count() == 1
    amendment(viewer_signer, drafted, original, seen=preview.seen)
