"""Review remains specific to a covering draft, receipt, assignment and route."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction

from cases.models import Case
from cases.tests.test_correction_services import cancel, correct, correct_part
from catalog.models import CaseKind, CaseType
from catalog.tests.kinds import CASE_TYPE
from clients.clinicians import update_affiliation, update_clinician
from consultations.tests.arrivals import consultation_args as consultation_args
from consultations.tests.conftest import (
    consultation_type as consultation_type,
)
from consultations.tests.conftest import (
    receiving_location as receiving_location,
)
from consultations.tests.conftest import (
    referring_lab as referring_lab,
)
from consultations.tests.conftest import (
    referring_pathologist as referring_pathologist,
)
from consultations.tests.conftest import (
    referring_site as referring_site,
)
from further_work.tests.test_domain import return_to_review
from histology.tests.helpers import accession_case
from intraoperative import selectors
from intraoperative.models import Entry, Outcome, Receipt
from intraoperative.tests.factories import conversation, correlation, receipt, result
from intraoperative.tests.test_domain import REASON, ready
from intraoperative.tests.test_material import corrected, voided
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import decided, raised
from signout.diagnosis import review_evidence, save_diagnosis
from signout.services import assign_case
from signout.tests.diagnosis_helpers import change

pytestmark = pytest.mark.django_db


def test_grouped_revision_and_each_return_to_the_same_state_need_review(
    assigned, parts, signer, pathologist, supervisor, accessioner, histotechnologist, reason
):
    ids = [p.pk for p in parts]
    draft = save_diagnosis(
        actor=signer,
        case_id=assigned.pk,
        parts=ids,
        text="Grouped example.",
        microscopic="Synthetic description.",
        comment="Original note.",
    )
    first = result(signer, receipt(signer, assigned))
    second = result(signer, receipt(signer, assigned, parts[1]))
    shown = selectors.review(signer, assigned.pk, "correlate", first.entry_id)
    assert shown.diagnosis["parts"] == "A, B"
    assert shown.diagnosis["comment"] == draft.comment
    assert shown.diagnosis["microscopic"] == draft.microscopic
    a = correlation(signer, first)
    b = correlation(signer, second, outcome=Outcome.MINOR)
    assert a.diagnosis_revision == b.diagnosis_revision and ready(assigned, signer)
    stale = selectors.review(signer, assigned.pk, "correlate", first.entry_id).seen
    edited = change(
        signer,
        draft,
        ids,
        text=draft.text,
        microscopic=draft.microscopic,
        comment="Edit.",
        expected_review=review_evidence(signer, assigned.pk, draft.pk),
    )
    change(
        signer,
        edited,
        ids,
        text=draft.text,
        microscopic=draft.microscopic,
        comment=draft.comment,
        expected_review=review_evidence(signer, assigned.pk, edited.pk),
    )
    assert not ready(assigned, signer)
    with pytest.raises(ValidationError, match="changed"):
        correlation(signer, first, reason=REASON, seen=stale)

    def renew():
        assert not ready(assigned, signer)
        updated = correlation(signer, first, reason=REASON)
        assert updated.diagnosis_revision.number == 3 and not ready(assigned, signer)
        correlation(signer, second, outcome=Outcome.MINOR, reason=REASON)
        assert ready(assigned, signer)

    renew()
    for user in (pathologist, signer):
        assign_case(
            actor=supervisor,
            case_id=assigned.pk,
            pathologist=user.pk,
            seen=assigned.assignments.get(replaced_by=None).pk,
            reason=REASON,
        )
        assert not ready(assigned, signer)
    renew()
    return_to_review(assigned, signer, histotechnologist)
    renew()
    issue = raised(accessioner, assigned, reason)
    assert not ready(assigned, signer)
    with pytest.raises(PermissionDenied):
        selectors.review(signer, assigned.pk, "correlate", first.entry_id)
    decided(accessioner, issue)
    renew()
    correct_part(accessioner, assigned, parts[0], site_text="Synthetic correction")
    renew()
    correct(accessioner, assigned, details={"clinical_history": "Corrected synthetic note."})
    renew()


def test_historical_participants_and_receiving_facts_do_not_follow_renames(
    drafted, signer, accessioner, pathologist, supervisor, clinician, billing
):
    pathologist.first_name = "Original"
    pathologist.save(update_fields=["first_name"])
    billing.first_name = "Recorder"
    billing.save(update_fields=["first_name"])
    link = clinician.affiliations.get()
    saved = receipt(accessioner, drafted, received_by_id=billing.pk)
    call = conversation(accessioner, drafted, speaker_id=pathologist.pk, affiliation_id=link.pk)
    reported = result(signer, saved, call_id=call.pk)
    correlation(signer, reported)
    update_clinician(
        actor=supervisor,
        clinician_id=clinician.pk,
        expected_revision=clinician.revision,
        reason=REASON,
        family_name="Updated",
    )
    update_affiliation(
        actor=supervisor,
        affiliation_id=link.pk,
        expected_revision=link.revision,
        is_active=False,
        reason=REASON,
    )
    for person in (billing, pathologist):
        person.first_name = "Updated"
        person.is_active = False
        person.save(update_fields=["first_name", "is_active"])
    assert ready(drafted, signer)
    history = selectors.history(signer, drafted.pk)[1][0]
    assert history["receipt"]["received_by_name"] == "Recorder"
    assert history["result"]["call"]["recipient_name"] == call.recipient_name
    assert history["result"]["call"]["speaker_name"] == "Original"
    corrected_result = result(
        signer, saved, call_id=call.pk, reason=REASON, preliminary="Corrected synthetic wording."
    )
    assert corrected_result.call_id == call.pk
    pending = receipt(accessioner, drafted)
    assert not selectors.review(signer, drafted.pk, "result", pending.entry_id).calls
    with pytest.raises(ValidationError):
        result(signer, pending, call_id=call.pk)
    with pytest.raises(ValidationError):
        receipt(accessioner, drafted, received_by_id=billing.pk)
    with pytest.raises(ValidationError):
        corrected(accessioner, saved, received_at=saved.received_at + timedelta(microseconds=1))


def test_order_site_correction_away_and_back_requires_explicit_resolution(
    drafted, signer, accessioner, clinic_site
):
    first = receipt(signer, drafted)
    recorded = result(signer, first)
    correlation(signer, recorded)
    for site in (clinic_site.pk, None):
        correct(accessioner, drafted, details={"site": site})
        assert not ready(drafted, signer)
        assert selectors.history(signer, drafted.pk)[1][0]["earlier_scope"]
    later = receipt(signer, drafted)
    with pytest.raises(ValidationError):
        result(signer, later, call_id=recorded.call_id)
    voided(signer, first)
    confirmed = result(signer, later)
    correlation(signer, confirmed)
    assert ready(drafted, signer)


def test_closed_and_cancelled_are_read_only_and_type_remains_stable(
    case, surgical, supervisor, accessioner
):
    opened = receipt(accessioner, case)
    voided(accessioner, opened)
    with pytest.raises(ValidationError, match="intraoperative consultation"):
        CASE_TYPE.change(supervisor, surgical, kind=CaseKind.CONSULTATION)
    with pytest.raises(IntegrityError, match="intraoperative consultation"), transaction.atomic():
        CaseType.objects.filter(pk=surgical.pk).update(kind=CaseKind.CONSULTATION)
    renamed = CASE_TYPE.change(supervisor, surgical, name="Local cases", is_active=False)
    assert renamed.kind == CaseKind.SURGICAL
    receipt(accessioner, case)
    cancel(supervisor, case)
    detail, rows = selectors.history(accessioner, case.pk)
    assert detail["cancelled_at"] and not detail["can_receive"]
    assert not rows[-1]["can_void"] and not rows[-1]["can_correct"]
    with pytest.raises(Case.DoesNotExist):
        receipt(accessioner, case)
    assert Receipt.objects.count() == 3


def test_excludes_cytology_markers_and_incoming_consultation_even_with_local_processing(
    accessioner, accession_args, consultation_args, nongyn, supervisor
):
    gyn = CASE_TYPE.make(supervisor, code="ZY", prefix="ZY", kind=CaseKind.GYN_CYTOLOGY)
    for args in (
        accession_args(case_type=gyn),
        accession_args(case_type=nongyn),
        consultation_args(),
    ):
        case = accession_case(actor=accessioner, **args)
        assert selectors.summary(accessioner, case.pk) == {
            "eligible": False,
            "can_receive": False,
            "count": 0,
        }
        with pytest.raises(Case.DoesNotExist):
            receipt(accessioner, case)
        with pytest.raises(IntegrityError, match="local surgical"), transaction.atomic():
            Entry.objects.create(case=case, part=case.parts.first(), number=1)


def test_no_new_receipt_after_type_changes_before_first_use(case, supervisor, accessioner):
    seen = selectors.review(accessioner, case.pk, "receive").seen
    changed = CASE_TYPE.change(supervisor, case.case_type, kind=CaseKind.CONSULTATION)
    with pytest.raises(Case.DoesNotExist):
        receipt(accessioner, case, seen=seen)
    assert not selectors.summary(supervisor, case.pk)["eligible"]
    CASE_TYPE.change(supervisor, changed, kind=CaseKind.SURGICAL)
    with pytest.raises(ValidationError, match="changed"):
        receipt(accessioner, case, seen=seen)
    assert not Entry.objects.exists()


def test_assigned_pathologist_may_report_before_grant_and_renamed_actor_must_review(
    ready_case, pathologist, supervisor
):
    from reports.tests.conftest import grant_sign_out

    assign_case(actor=supervisor, case_id=ready_case.pk, pathologist=pathologist.pk, seen=None)
    part = ready_case.parts.first()
    save_diagnosis(actor=pathologist, case_id=ready_case.pk, parts=[part.pk], text="Example A.")
    saved = receipt(pathologist, ready_case)
    recorded = result(pathologist, saved)
    with pytest.raises(PermissionDenied):
        correlation(pathologist, recorded)
    grant_sign_out(pathologist)
    reviewed = selectors.review(pathologist, ready_case.pk, "correlate", saved.entry_id)
    pathologist.first_name = "Current"
    pathologist.save(update_fields=["first_name"])
    with pytest.raises(ValidationError, match="changed"):
        correlation(pathologist, recorded, seen=reviewed.seen)
    assert correlation(pathologist, recorded).recorded_by_name == "Current"


def test_repeated_hour_uses_elapsed_instants_and_keeps_fractions(
    accessioner, accession_args, supervisor, signer
):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("America/New_York")
    start = datetime(2025, 3, 8, 12, tzinfo=UTC)
    case = accession_case(
        actor=accessioner, **accession_args(collected_on=start.date(), received_at=start)
    )
    assign_case(actor=supervisor, case_id=case.pk, pathologist=signer.pk, seen=None)
    gap = datetime(2025, 3, 9, 2, 30, tzinfo=zone)
    with pytest.raises(ValidationError, match="valid receipt date"):
        receipt(accessioner, case, received_at=gap)
    first = datetime(2025, 11, 2, 1, 45, 0, 234567, tzinfo=zone, fold=0)
    second = datetime(2025, 11, 2, 1, 15, 0, 234568, tzinfo=zone, fold=1)
    saved = receipt(accessioner, case, received_at=first)
    matching = conversation(signer, case, occurred_at=second)
    result(signer, saved, call_id=matching.pk)
    shown = selectors.history(signer, case.pk)[1][0]
    elapsed = shown["result"]["reported_at"] - shown["receipt"]["received_at"]
    assert elapsed == timedelta(minutes=30, microseconds=1)


def test_history_queries_are_bounded_and_exclude_patient_identity(drafted, signer):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    def observed():
        with CaptureQueriesContext(connection) as captured:
            rows = selectors.history(signer, drafted.pk)[1]
        assert not any("patients_patient" in item["sql"] for item in captured)
        return len(rows), len(captured)

    first = conversation(signer, drafted)
    recorded = result(signer, receipt(signer, drafted), call_id=first.pk)
    correlation(signer, recorded)
    size, budget = observed()
    assert size == 1 and budget <= 20
    for _ in range(4):
        result(signer, receipt(signer, drafted), call_id=first.pk)
    assert observed() == (5, budget)
