"""A signature freezes reviewed preparation identities and printed adequacy only."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from cases.tests.issued import correct_part
from catalog.selectors import current_revision
from core import signoffs
from core.models import AuditEvent, SignOff
from cytology.models import PartRecord, Screening, ScreeningSlide
from cytology.parts import part_records, record_part
from cytology.tests.conftest import cyto_case as cyto_case
from cytology.tests.conftest import cyto_parts as cyto_parts
from cytology.tests.conftest import screener as screener
from cytology.tests.screen_helpers import block, details, direct, screen
from histology.cytology import record_cell_block, record_direct
from histology.models import Block, Slide
from histology.tests.test_cytology import block_args, direct_args, withdraw
from histology.tests.test_cytology_storage import insert_block, insert_slide
from histology.tests.test_staining_services import cut, done, reject
from jobs.models import Notice
from referrals import dispatch, returns, sources
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from referrals.tests.test_dispatch import scanning, sending
from referrals.tests.test_sources import intake
from reports import amendments, calls, content, seen, selectors, services
from reports.models import AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment, saved
from reports.tests.conftest import grant_sign_out, nothing_signed, part_ids, seen_by, sign
from reports.tests.test_amendment_release import review
from reports.tests.test_call_history import recipient as recipient
from reports.tests.test_call_history import recording
from reports.tests.test_marker_issuance import ordinary, record
from reports.tests.test_marker_issuance import stain as stain
from reports.tests.test_referral_release import correct
from reports.tests.test_referral_release import issue as issue_summary
from reports.tests.test_report_call_log import AFTER
from reports.tests.test_report_call_log import place as place
from reports.tests.test_review_round1_storage import archive
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.diagnosis import save_diagnosis
from signout.services import assign_case

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

FIRST = "Example first assessment.\nSecond line."
SECOND = "Example second assessment."
REVISED = "Revised example.\nAnother line."
NOTE = "Private screening note."
REASON = "Corrected the example wording."


def diagnose(case, author, supervisor, parts=None):
    from cytology.workflow import has_workflow
    from signout.diagnosis import review_evidence

    assign_case(actor=supervisor, case_id=case.pk, pathologist=author.pk, seen=None)
    save_diagnosis(
        actor=author,
        case_id=case.pk,
        parts=parts or part_ids(case),
        text="Example grouped finding.",
        expected_review=review_evidence(author, case.pk) if has_workflow(case.pk) else None,
    )


@pytest.fixture
def ready(cyto_case, cyto_parts, screener, histotechnologist, he, supervisor, signer, lab):
    case, tech = cyto_case, histotechnologist
    a, b = cyto_parts
    record_part(
        actor=screener,
        case_id=case.pk,
        part_id=a.pk,
        evidence=part_records(screener, case.pk)[0].evidence,
        adequacy=FIRST,
        volume="318.00700",
    )
    details(screener, b, SECOND)
    cell = block(screener, a)
    cut(tech, case, cell, kind="unstained")
    slides = cut(tech, case, cell, count=2)
    one = direct(screener, a, he)
    two = direct(screener, b, he, "liquid_based")
    done(tech, case, one, two, *slides)
    for code in ("B-1", "A1", "A-1"):
        screen(screener, case, code, notes=NOTE)
    diagnose(case, signer, supervisor)
    return case


def test_original_review_and_internal_evidence_stay_separate(
    ready, signer, viewer_signer, screener, histotechnologist, cyto_parts, he, identified, assistant
):
    case = ready
    a, b = cyto_parts
    reject(histotechnologist, case, direct(screener, a, he), to_cut_again=False)
    withdraw(assistant, b, block(screener, b))
    shown = selectors.preview_content(signer, case.pk)
    assert not shown.blockers
    assert shown.content["patient"]["family_name"] is None
    assert shown.content["cytology"] == {
        "format": "pl.cytology/1",
        "parts": [
            {
                "designator": "A",
                "adequacy": FIRST,
                "preparations": [
                    {"code": "A-1", "kind": "Cytospin", "slides": []},
                    {"code": "A1", "kind": "Cell block", "slides": ["A1-2", "A1-3"]},
                ],
            },
            {
                "designator": "B",
                "adequacy": SECOND,
                "preparations": [
                    {"code": "B-1", "kind": "Liquid-based preparation", "slides": []},
                ],
            },
        ],
    }
    assert [part["site"] for part in shown.content["parts"]] == [a.site_text, b.site_text]
    assert shown.content["diagnoses"][0]["parts"] == ["A", "B"]
    with pytest.raises(PermissionDenied):
        selectors.preview_content(screener, case.pk)
    issue = sign(signer, case, seen=shown.seen)
    with pytest.raises(PermissionDenied):
        selectors.version_content(signer, issue.number)
    document = selectors.version_content(viewer_signer, issue.number)
    review = {
        "version": issue.number,
        "signer": {"id": signer.pk, "name": signoffs.name_of(signer)},
        "signed_at": content.local_instant(issue.signed_at),
    }
    assert document["cytology"] == shown.content["cytology"] | {"review": review}
    assert content.seen_claim(document) == seen.read(shown.seen).content
    off = SignOff.objects.get(record_id=issue.pk, record_type="reports.reportversion")
    assert signoffs.intact(off)
    assert signoffs.signed(off)["record"]["content_sha256"] == content.checksum(
        content.canonical(document)
    )
    event = AuditEvent.objects.get(action=services.AUDIT_ACTION)
    assert event.actor_id == signer.pk
    for value in (NOTE, "318.00700", "Synthetic block.", signoffs.name_of(screener)):
        assert value not in str(document)
    for value in (FIRST.splitlines()[0], SECOND, NOTE, "318.00700", identified.family_name):
        assert value not in str(
            (shown.seen, event.before, event.after, list(Notice.objects.values()))
        )


def test_recording_more_material_is_closed_by_original_issue(
    ready, signer, screener, he, cyto_parts
):
    part = cyto_parts[1]
    slide = direct_args(screener, part, he)
    cell = block_args(screener, part)
    sign(signer, ready)
    before = archive(Block, Slide, Screening, ScreeningSlide, PartRecord, AuditEvent)
    for action, data in ((record_direct, slide), (record_cell_block, cell)):
        with pytest.raises(ValidationError):
            action(**data)
    with pytest.raises(IntegrityError, match="open case"), transaction.atomic():
        insert_slide(part, screener, current_revision(he), number=2)
    with pytest.raises(IntegrityError, match="open case"), transaction.atomic():
        insert_block(part, screener)
    assert archive(*before) == before


def test_rejected_part_keeps_its_disposition_and_no_adequacy_editor(
    cyto_case,
    cyto_parts,
    screener,
    histotechnologist,
    he,
    signer,
    supervisor,
    lab,
    accessioner,
    reason,
    viewer_signer,
):
    a, b = cyto_parts
    details(screener, a, FIRST)
    details(screener, b, SECOND)
    done(histotechnologist, cyto_case, direct(screener, a, he, "smear"))
    screen(screener, cyto_case)
    assert "cytology" not in selectors.preview_content(signer, cyto_case.pk).content
    with pytest.raises(ValidationError) as blocked:
        sign(signer, cyto_case)
    assert blocked.value.code == "not_ready"
    issue = raised(accessioner, cyto_case, reason, b)
    decided(accessioner, issue, "reject", reviewed_material=True)
    diagnose(cyto_case, signer, supervisor, parts=[a.pk])
    issued = sign(signer, cyto_case)
    body = selectors.version_content(viewer_signer, issued.number)
    assert body["parts"][1]["rejected"] is True and body["parts"][1]["dispositions"]
    assert len(body["cytology"]["parts"]) == 1 and SECOND not in str(body)
    with pytest.raises(ValidationError):
        saved(signer, cyto_case, issued, values=[("adequacy:B", REVISED)])


def test_assigned_signer_grant_and_factor_are_rechecked(
    ready, signer, viewer_signer, screener, make_user
):
    with pytest.raises(ValidationError) as denied:
        sign(viewer_signer, ready)
    assert denied.value.code == "not_yours"
    with pytest.raises(PermissionDenied):
        sign(grant_sign_out(make_user("example-admin", "admin")), ready)
    with pytest.raises(ValidationError) as denied:
        sign(signer, ready, password="incorrect")
    assert "password" in denied.value.message_dict
    original = seen_by(signer, ready)
    with pytest.raises(PermissionDenied):
        sign(signer, ready, seen=original, request_user=screener)
    signer.user_permissions.clear()
    with pytest.raises(PermissionDenied):
        sign(signer, ready, seen=original)
    assert nothing_signed()


def test_an_undone_change_still_requires_review_and_a_current_clock(
    ready, signer, screener, he, cyto_parts, histotechnologist, monkeypatch
):
    first = selectors.preview_content(signer, ready.pk)
    for notes in ("Another private note.", NOTE):
        corrected = screen(screener, ready, action="correct", notes=notes, reason=REASON)
    now = selectors.preview_content(signer, ready.pk)
    assert first.content == now.content
    assert seen.read(now.seen).work == seen.read(first.seen).work + 2
    with monkeypatch.context() as patch:
        patch.setattr(
            services, "_database_clock", lambda: corrected.recorded_at - timedelta(microseconds=1)
        )
        with pytest.raises(ValidationError) as refused:
            sign(signer, ready, seen=now.seen)
        assert refused.value.code == "clock"
    another = direct(screener, cyto_parts[1], he)
    reject(histotechnologist, ready, another, to_cut_again=False)
    after = selectors.preview_content(signer, ready.pk)
    assert after.content == first.content
    for stale in (first.seen, now.seen):
        with pytest.raises(ValidationError) as refused:
            sign(signer, ready, seen=stale)
        assert refused.value.code == "changed"
    assert nothing_signed()
    assert sign(signer, ready, seen=after.seen).sequence == 1


def test_a_revised_source_and_adequacy_require_updated_screenings(
    ready, signer, screener, accessioner, cyto_parts, viewer_signer
):
    claim = seen_by(signer, ready)
    correct_part(
        actor=accessioner,
        case_id=ready.pk,
        part_id=cyto_parts[0].pk,
        site_text="Updated example source.",
        reason=REASON,
    )
    details(screener, cyto_parts[1], REVISED, REASON)
    for code in ("B-1", "A-1", "A1"):
        preview = selectors.preview_content(signer, ready.pk)
        assert preview.blockers and "cytology" not in preview.content
        with pytest.raises(ValidationError) as refused:
            sign(signer, ready, seen=claim)
        assert refused.value.code == "not_ready"
        screen(screener, ready, code, reason=REASON)
    with pytest.raises(ValidationError) as refused:
        sign(signer, ready, seen=claim)
    assert refused.value.code == "changed"
    issue = sign(signer, ready)
    body = selectors.version_content(viewer_signer, issue.number)
    assert body["parts"][0]["site"] == "Updated example source."
    assert body["cytology"]["parts"][1]["adequacy"] == REVISED


def test_errors_at_delivery_undo_the_whole_signature(ready, signer, monkeypatch):
    before = archive(AuditEvent, PartRecord, Screening, ScreeningSlide, ReportFile, Notice)
    claim = seen_by(signer, ready)

    def fail(version_id):
        assert ReportVersion.objects.filter(pk=version_id).exists()
        raise RuntimeError("Example failure.")

    with monkeypatch.context() as patch:
        patch.setattr(services.report_notices, "record_notices", fail)
        with pytest.raises(RuntimeError, match="Example failure"):
            sign(signer, ready, seen=claim)
    assert archive(*before) == before
    assert nothing_signed()
    sign(signer, ready, seen=claim)


def test_only_adequacy_can_change_and_each_signature_keeps_its_own_attribution(
    ready, signer, viewer_signer
):
    case, colleague = ready, viewer_signer
    original = sign(signer, case)
    addition = addendum(signer, case, original)
    before = archive(ReportVersion, ReportFile, SignOff)
    history = archive(PartRecord, Screening, ScreeningSlide)
    first = selectors.version_content(colleague, original.number)["cytology"]
    assert selectors.version_content(colleague, addition.number)["cytology"] == first
    key = "adequacy:A"
    for values in (
        [("adequacy:C", REVISED)],
        [("preparations:A", REVISED)],
        [("review:A", REVISED)],
        [("recorder:A", REVISED)],
        [(key, FIRST)],
        [(key, 1)],
        [(key, "  \n")],
        [(key, "a" * 2001)],
        [(key, REVISED), (key, "Another value.")],
    ):
        with pytest.raises(ValidationError):
            saved(colleague, case, addition, values=values)
    assert AmendmentRevision.objects.count() == 1
    head = saved(
        colleague,
        case,
        addition,
        values=[("clinical_history", "Example history."), (key, REVISED), ("site:B", "New site.")],
        reason=REASON,
    )
    assert head.changes == ["Site (B)", "Adequacy (A)", "Clinical history"]
    editor = amendments.amendment_editor(colleague, case.pk, addition.pk)
    field = next(item for item in editor.fields if item.key == key)
    assert field.required and field.limit == 2000 and field.label == "Adequacy (A)"
    shown = review(colleague, case, addition)
    assert shown.values[key] == REVISED
    replacement = amendment(colleague, case, addition, seen=shown.seen)
    corrected = selectors.version_content(colleague, replacement.number)
    a, b = first["parts"]
    changed = a | {
        "adequacy": REVISED,
        "recorder": signoffs.name_of(colleague),
        "recorded_at": content.iso_instant(replacement.signed_at),
        "corrected_in": replacement.number,
    }
    assert corrected["cytology"] == first | {"parts": [changed, b]}
    assert corrected["amendment"]["reason"] == REASON and corrected["amendment"]["preserved"]
    other = amendment(signer, case, original)
    later = addendum(signer, case, replacement)
    for issue in (other, later):
        body = selectors.version_content(colleague, issue.number)
        assert body["cytology"] == corrected["cytology"]
        assert body["parts"][0]["site"] == "Updated site"
    final = amendment(signer, case, replacement, values=[(key, FIRST)], reason=REASON)
    newest = selectors.version_content(colleague, final.number)
    assert newest["cytology"] == first | {
        "parts": [
            a
            | {
                "recorder": signoffs.name_of(signer),
                "recorded_at": content.iso_instant(final.signed_at),
                "corrected_in": final.number,
            },
            b,
        ]
    }
    assert newest["amendment"]["preserved"] == corrected["amendment"]["preserved"]
    assert archive(*history) == history
    for model, rows in before.items():
        assert list(model.objects.order_by("pk").values()[: len(rows)]) == rows
    for event in AuditEvent.objects.filter(object_type__startswith="reports."):
        assert "Revised example." not in str((event.after, event.before, event.reason))


def test_a_send_and_return_require_a_fresh_review_without_erasing_coverage(
    ready, signer, supervisor, outside, inside
):
    before = selectors.preview_content(signer, ready.pk)
    request = dispatch.send(**sending(supervisor, ready, outside, Block.objects.get()))
    away = selectors.preview_content(signer, ready.pk)
    returns.scan(**scanning(supervisor, request, inside))
    returned = selectors.preview_content(signer, ready.pk)
    assert len({before.seen, away.seen, returned.seen}) == 3
    assert before.content == returned.content and not returned.blockers
    for stale in (before.seen, away.seen):
        with pytest.raises(ValidationError) as exc:
            sign(signer, ready, seen=stale)
        assert exc.value.code == "changed"
    assert sign(signer, ready, seen=returned.seen).sequence == 1


def test_an_adequacy_correction_coexists_with_marker_send_out_and_call_log_changes(
    ready,
    signer,
    viewer_signer,
    histotechnologist,
    screener,
    stain,
    supervisor,
    outside,
    place,
    accessioner,
    recipient,
):
    source = Slide.objects.get(block__isnull=False, number=2)
    extra = ordinary(histotechnologist, ready, source, stain)
    screen(screener, ready, "A1", reason="Additional checked slide.")
    marker = record(signer, ready, slide_id=extra.pk, narrative="First marker example.")
    sent = dispatch.send(**sending(supervisor, ready, outside, source))
    first = sign(signer, ready)
    attachment = sources.upload(**intake(supervisor, sent))
    added = issue_summary(viewer_signer, ready, first, attachment)
    place(AFTER)
    calls.record_call(**recording(accessioner, ready, recipient))
    edited = correct(
        viewer_signer,
        ready,
        added,
        values=[(f"marker:{marker.output}:narrative", "Revised marker."), ("adequacy:A", REVISED)],
        correct_call_log=True,
    )
    document = selectors.version_content(viewer_signer, edited.number)
    assert document["amendment"]["changes"] == [
        "Adequacy (A)",
        f"Marker text ({marker.output})",
        "Send-out summary",
        "Printed call log",
    ]
    assert document["cytology"]["review"]["version"] == first.number
    assert document["cytology"]["parts"][0]["corrected_in"] == edited.number
    assert document["markers"][0]["corrected_in"] == edited.number
    assert document["amendment"]["referral"]["corrected_in"] == edited.number
    assert document["call_log"]["entries"]
    sibling = amendment(signer, ready, first)
    latest = selectors.version_content(viewer_signer, sibling.number)
    assert latest["cytology"] == document["cytology"] and latest["markers"] == document["markers"]
    assert "referral" not in latest["amendment"]
