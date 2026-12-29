"""Exercise the report guards with independently checksummed direct writes."""

from copy import deepcopy
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone

from cases.models import Case
from cases.tests.test_correction_services import cancel, correct, move
from cases.tests.test_correction_services import other_patient as other_patient
from core.models import SignOff
from histology.checking import handoffs, mark_ready_again, send_back
from histology.microtomy import prepare_from_part
from histology.tests.test_staining_services import done, reject
from intraoperative import reporting
from intraoperative.models import Kind, Outcome
from intraoperative.tests.factories import correlation, receipt, result
from reports import content, selectors
from reports.models import AmendmentRevision, ReportFile, ReportVersion
from reports.tests.addenda import addendum
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.amendments import amendment
from reports.tests.conftest import part_ids, sign
from reports.tests.gynecology_helpers import before_remote_sites, before_result_flags
from reports.tests.test_addendum_database import raw_addendum, raw_document
from reports.tests.test_cytology_database import changed, original_body
from reports.tests.test_database import at_commit, insert_file, insert_version
from reports.tests.test_intraoperative_release import PRELIMINARY, REASON, no_issue, pending, void
from reports.tests.test_review_round1_storage import applied, archive, migrate, restore_release
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.diagnosis import review_evidence, save_diagnosis
from signout.services import assign_case

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("synthetic_pdf")]

PRIOR = ("reports", "0024_consultation_amendment_site")
CURRENT = ("reports", "0025_intraoperative_release")
SECTION = ("intraoperative",)
ROW = (*SECTION, "entries", 0)
GUARD = "reports_reportversion_reviewed_intraoperative"


def refused(case, user, document, at):
    with pytest.raises(IntegrityError) as problem, transaction.atomic():
        insert_version(case, user, document=document, at=at)
    assert problem.value.__cause__.diag.constraint_name == GUARD
    no_issue()


def test_direct_original_requires_exact_reviews_and_fields(slide_case, signer, viewer_signer):
    case, slide = slide_case
    row = receipt(signer, case, kind=Kind.FROZEN)
    for step in ("receipt", "result"):
        at = timezone.now()
        refused(case, signer, original_body(case, signer, at), at)
        if step == "receipt":
            reported = result(signer, row, block_ids=[slide.block_id], slide_ids=[slide.pk])
    current = correlation(signer, reported)
    early = current.recorded_at - timedelta(microseconds=1)
    refused(case, signer, original_body(case, signer, early), early)
    at = timezone.now()
    valid = original_body(case, signer, at)
    missing = deepcopy(valid)
    del missing["intraoperative"]
    refused(case, signer, missing, at)
    for path, value in (
        (SECTION, None),
        ((*SECTION, "format"), "wrong"),
        ((*SECTION, "entries"), []),
        ((*SECTION, "entries"), valid["intraoperative"]["entries"] * 2),
        ((*ROW, "number"), 1.0),
        ((*ROW, "designator"), "B"),
        ((*ROW, "kind"), "touch"),
        ((*ROW, "call_sequence"), 1.0),
        ((*ROW, "speaker_name"), "Different"),
        ((*ROW, "recipient_name"), "Private"),
        ((*ROW, "read_back"), True),
        ((*ROW, "materials"), []),
        ((*ROW, "materials", 0, "identifier"), "A55"),
        ((*ROW, "materials", 1, "status"), "Rejected"),
        ((*ROW, "received_at"), content.local_instant(at)),
        ((*ROW, "reported_at"), content.local_instant(at)),
        ((*ROW, "reviewed_at"), content.local_instant(at)),
        ((*ROW, "outcome"), "major"),
        ((*ROW, "preliminary"), "Changed"),
        ((*ROW, "deferred"), True),
        ((*ROW, "reviewer"), "Different"),
        ((*ROW, "corrected_in"), "R1"),
        (("diagnoses", 0, "comment"), "Unreviewed"),
        (("diagnoses", 0, "microscopic"), "Unreviewed"),
        (("parts", 0, "gross"), "Unreviewed"),
        (("internal",), "Extra text"),
    ):
        refused(case, signer, changed(valid, path, value), at)
    refused(case, viewer_signer, original_body(case, viewer_signer, at), at)
    key, _ = insert_version(case, signer, document=valid, at=at)
    insert_file(key)
    at_commit()
    assert selectors.version_content(viewer_signer, valid["version"]["number"]) == valid


def test_absent_and_void_entries_cannot_supply_a_section(drafted, signer):
    at = timezone.now()
    invalid = original_body(drafted, signer, at) | {"intraoperative": {"entries": []}}
    refused(drafted, signer, invalid, at)
    with pytest.raises(ValueError):
        reporting.check_document(invalid, drafted.pk)
    row = receipt(signer, drafted)
    correlation(signer, result(signer, row))
    printed = reporting.project(drafted.pk)
    void(signer, row)
    at = timezone.now()
    invalid = original_body(drafted, signer, at) | {"intraoperative": printed}
    refused(drafted, signer, invalid, at)
    with pytest.raises(ValueError):
        reporting.check_document(invalid, drafted.pk)


@pytest.mark.parametrize(
    "change", ["authority", "assignment", "hold", "handoff", "cancel", "patient", "site"]
)
def test_neither_reversal_nor_a_matching_signature_renews_an_obsolete_review(
    drafted,
    signer,
    viewer_signer,
    supervisor,
    accessioner,
    patient,
    other_patient,
    clinic_site,
    reason,
    change,
):
    row = receipt(signer, drafted)
    reported = result(signer, row, preliminary=PRELIMINARY)
    correlation(signer, reported)
    initial = reporting.project(drafted.pk)
    if change == "authority":
        signer.user_permissions.clear()
    elif change == "assignment":
        for owner in (viewer_signer, signer):
            assign_case(
                actor=supervisor,
                case_id=drafted.pk,
                pathologist=owner.pk,
                seen=drafted.assignments.get(replaced_by=None).pk,
                reason=REASON,
            )
    elif change == "hold":
        decided(accessioner, raised(accessioner, drafted, reason))
    elif change == "handoff":
        back = send_back(
            actor=signer, case_id=drafted.pk, seen_handoffs=handoffs(drafted.pk), reason=REASON
        )
        mark_ready_again(actor=supervisor, case_id=drafted.pk, send_back_id=back.pk)
    elif change == "cancel":
        claim = selectors.preview_content(signer, drafted.pk).seen
        cancel(supervisor, drafted)
    elif change == "patient":
        move(supervisor, drafted, patient, other_patient)
        move(supervisor, drafted, other_patient, patient)
    else:
        correct(supervisor, drafted, details={"site": clinic_site.pk})
        correct(supervisor, drafted, details={"site": None})
    now = timezone.now()
    refused(drafted, signer, original_body(drafted, signer, now) | {"intraoperative": initial}, now)
    if change == "authority":
        return
    if change == "cancel":
        with pytest.raises(Case.DoesNotExist):
            selectors.preview_content(signer, drafted.pk)
        with pytest.raises(ValidationError):
            sign(signer, drafted, seen=claim)
        no_issue()
        return
    shown = selectors.preview_content(signer, drafted.pk)
    assert shown.blockers
    assert PRELIMINARY not in str(shown.content)
    if change in ("patient", "site"):
        void(signer, row)
    else:
        correlation(signer, reported, reason=REASON)
    sign(signer, drafted)


def test_rejected_part_without_a_diagnosis_keeps_its_current_disposition(
    assigned, signer, viewer_signer, accessioner, reason
):
    a, b = assigned.parts.order_by("sequence")
    report = result(signer, receipt(signer, assigned, part=b))
    decided(accessioner, raised(accessioner, assigned, reason, b), "reject", reviewed_material=True)
    save_diagnosis(
        actor=signer,
        case_id=assigned.pk,
        parts=[a.pk],
        text="First part example.",
        expected_review=review_evidence(signer, assigned.pk),
    )
    pending(signer, assigned)
    correlation(signer, report, outcome=Outcome.DEFERRED)
    issued = sign(signer, assigned)
    body = selectors.version_content(viewer_signer, issued.number)
    assert body["parts"][1]["rejected"] and body["parts"][1]["dispositions"]
    assert body["intraoperative"]["entries"][0]["outcome"] == "deferred"
    assert body["intraoperative"]["entries"][0]["preliminary"] == report.preliminary
    assert addendum(signer, assigned, issued).sequence == 2


def test_touch_preparation_and_later_rejection_keep_the_exact_local_identifier(
    drafted, signer, viewer_signer, histotechnologist, he
):
    (slide,) = prepare_from_part(
        actor=histotechnologist,
        case_id=drafted.pk,
        part_id=part_ids(drafted)[0],
        first=1,
        count=1,
        kind="touch",
        stain=he.pk,
    )
    done(histotechnologist, drafted, slide)
    row = receipt(signer, drafted, kind=Kind.TOUCH)
    report = result(signer, row, slide_ids=[slide.pk])
    correlation(signer, report)
    assert reporting.project(drafted.pk)["entries"][0]["materials"] == [
        {"identifier": "A-1", "status": "Active"}
    ]
    reject(histotechnologist, drafted, slide, to_cut_again=False)
    pending(signer, drafted)
    correlation(signer, report, reason=REASON)
    issued = sign(signer, drafted)
    later = addendum(signer, drafted, issued)
    for version in (issued, later):
        body = selectors.version_content(viewer_signer, version.number)
        assert body["intraoperative"]["entries"][0]["materials"] == [
            {"identifier": "A-1", "status": "Rejected"}
        ]


def test_supplement_cannot_refresh_or_change_the_signed_section(drafted, signer):
    correlation(signer, result(signer, receipt(signer, drafted)))
    first = sign(signer, drafted)
    target = ReportVersion.objects.with_content().get(pk=first.pk)
    valid = raw_document(target, signer)
    for path, value in (
        (SECTION, None),
        ((*ROW, "number"), 1.0),
        ((*ROW, "call_sequence"), 1.0),
        ((*ROW, "outcome"), "minor"),
        ((*ROW, "preliminary"), "Different"),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            raw_addendum(target, signer, document=changed(valid, path, value))
    assert ReportVersion.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_populated_upgrade_and_reversal_protect_retained_records(drafted, signer, slide_case):
    case, _ = slide_case
    with restore_release():
        migrate(PRIOR)
        assert CURRENT not in applied()
        with before_remote_sites():
            first = sign(signer, drafted)
            second = amendment(signer, drafted, first)
            records = archive(ReportVersion, ReportFile, SignOff, AmendmentRevision)
            migrate(CURRENT)
            assert CURRENT in applied() and archive(*records) == records
            migrate(PRIOR)
            migrate(CURRENT)
            assert archive(*records) == records
            added = addendum(signer, drafted, second)
            assert added.sequence == 3
            row = receipt(signer, case)
            with pytest.raises(DatabaseError, match="Refusing to remove intraoperative"):
                migrate(PRIOR)
            assert CURRENT in applied()
            with before_result_flags():
                correlation(signer, result(signer, row))
                sign(signer, case)
            with pytest.raises(DatabaseError, match="Refusing to remove intraoperative"):
                migrate(PRIOR)
            assert CURRENT in applied()
