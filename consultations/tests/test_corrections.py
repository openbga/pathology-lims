"""Attributable corrections and access to a single historical marking."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied, ValidationError

from cases.models import Case, CaseCorrection
from cases.services import accession_case
from cases.tests.test_correction_services import cancel, correct, correct_part
from clients.models import Clinician, ClinicianAffiliation
from consultations import selectors
from consultations.models import PROTECTED_FIELDS, ReceiptRevision, SourceRevision
from consultations.services import correct_receipt, correct_source, reveal_receipt
from core import access
from core.models import AccessKind, AuditEvent, RevealConfirmationRule

from .arrivals import DIAGNOSIS, MARKING, REFERENCE
from .arrivals import consultation_args as consultation_args
from .test_intake import commit_checks

pytestmark = pytest.mark.django_db

REASON = "Compare with the original request."


@pytest.fixture
def outside(accessioner, consultation_args):
    receipt = accession_case(actor=accessioner, **consultation_args())
    commit_checks()
    return Case.objects.get(pk=receipt.pk)


def source_details(actor, case):
    return dict(
        actor=actor,
        case_id=case.pk,
        shown=selectors.correction_evidence(actor, case.pk),
        party=selectors.source_party(
            actor, case.client_id, case.site_id, case.ordering_clinician_id
        ),
        reference=REFERENCE,
        diagnosis="Another outside example.",
        reason=REASON,
    )


def receipt_details(actor, case):
    line = selectors.receipt_lines(actor, case.pk).get()
    return dict(
        actor=actor,
        case_id=case.pk,
        line_id=line.pk,
        shown=selectors.correction_evidence(actor, case.pk, line_id=line.pk),
        marking="",
        unmarked=True,
        description="Synthetic description",
        designation="Synthetic designation",
        reason=REASON,
    )


def test_correct_order_and_source_together(outside, accessioner, supervisor):
    previous = selectors.latest_source(accessioner, outside.pk)
    contact = Clinician.objects.create(family_name="Example", given_names="Kai")
    link = ClinicianAffiliation.objects.create(clinician=contact, client=outside.client)
    details = source_details(supervisor, outside)
    details.update(
        reference="Example 02",
        party=selectors.source_party(supervisor, outside.client_id, None, contact.pk),
    )
    row = correct_source(**details)
    commit_checks()
    outside.refresh_from_db()
    assert outside.revision == 2
    assert outside.ordering_clinician_id == row.clinician_id == contact.pk
    assert outside.site_id is row.site_id is row.site_revision is None
    assert outside.submitter_reference == row.reference == details["reference"]
    assert row.affiliation_id == link.pk and row.sequence == 2 and row.previous == previous
    assert (
        row.actor == supervisor and row.reason == REASON and row.diagnosis == details["diagnosis"]
    )
    correction = CaseCorrection.objects.get()
    assert correction == row.correction and correction.recorded_by == supervisor
    assert correction.reason == REASON
    assert correction.before == {
        "ordering_clinician": previous.clinician_id,
        "site": previous.site_id,
        "site_name": previous.site.name,
        "submitter_reference": REFERENCE,
    }
    assert correction.after == {
        "ordering_clinician": contact.pk,
        "site": None,
        "submitter_reference": "Example 02",
    }
    first, second = selectors.source_revisions(accessioner, outside.pk)
    assert (
        first.actor == accessioner and first.diagnosis == DIAGNOSIS and first.reference == REFERENCE
    )
    assert second == row and "submission_digest" in first.get_deferred_fields()
    with pytest.raises(ValidationError, match="changed"):
        correct_source(**details)


def test_source_only_edit_has_its_own_evidence(outside, accessioner, supervisor, billing):
    details = source_details(accessioner, outside)
    before = selectors.intake_evidence(billing, outside.pk)
    for changes in (
        {"reason": "  "},
        {"diagnosis": DIAGNOSIS},
        {"diagnosis": ""},
        {"reference": ""},
        {"shown": None},
        {"shown": details["shown"] + "x"},
        {"actor": supervisor},
        {"party": details["party"] | {"client_id": outside.client_id + 1}},
    ):
        with pytest.raises(ValidationError):
            correct_source(**(details | changes))
    with pytest.raises(PermissionDenied):
        correct_source(**(details | {"actor": billing}))
    revised = correct_source(**details)
    commit_checks()
    assert revised.previous_id == before[0]
    assert selectors.intake_evidence(billing, outside.pk) == (revised.pk, before[1])
    assert not CaseCorrection.objects.exists()
    assert SourceRevision.objects.count() == 2


def test_names_are_current_but_party_revisions_are_historical(outside, accessioner):
    details = source_details(accessioner, outside)
    Clinician.objects.filter(pk=outside.ordering_clinician_id).update(
        family_name="Changed", revision=2
    )
    original = selectors.latest_source(accessioner, outside.pk)
    assert original.clinician.family_name == "Changed"
    assert original.clinician.revision == 2 and original.clinician_revision == 1
    with pytest.raises(ValidationError, match="referring"):
        correct_source(**details)
    fresh = source_details(accessioner, outside)
    revised = correct_source(**fresh)
    assert revised.clinician_revision == 2
    ClinicianAffiliation.objects.filter(pk=original.affiliation_id).update(
        is_active=False, revision=2
    )
    with pytest.raises(ValidationError, match="referring"):
        correct_source(**fresh)
    first, second = selectors.source_revisions(accessioner, outside.pk)
    assert not first.affiliation.is_active and second.affiliation_revision == 1
    assert first.diagnosis == DIAGNOSIS and first.clinician_id == second.clinician_id


def test_keep_receipt_identity_and_allow_optional_details(
    outside, accessioner, viewer_accessioner, supervisor, stat, punch
):
    stale = source_details(accessioner, outside)
    for changes in (
        {"ordering_clinician": None},
        {"site": None},
        {"submitter_reference": "Another"},
        {"received_at": outside.received_at - timedelta(minutes=1)},
        {"received_by": supervisor.pk},
    ):
        with pytest.raises(ValidationError, match="consultation"):
            correct(accessioner, outside, details=changes)
    correct(accessioner, outside, details={"priority": stat.pk})
    with pytest.raises(ValidationError, match="changed"):
        correct_source(**stale)
    part = outside.parts.get()
    for changes in ({"containers": 1}, {"container_label": "Example"}, {"pieces": 2}):
        with pytest.raises(ValidationError):
            correct_part(viewer_accessioner, outside, part, **changes)
    correct_part(accessioner, outside, part, procedure=punch.pk, site_text="Example group")
    correct_part(accessioner, outside, part, procedure=None, fixative=None, containers=None)
    commit_checks()
    part.refresh_from_db()
    assert part.site_text == "Example group" and part.revision == 3 and part.procedure_id is None


def test_correct_marking_then_reveal_earlier_value(
    outside, viewer_accessioner, accessioner, billing, rf
):
    before = selectors.intake_evidence(billing, outside.pk)
    line = selectors.receipt_lines(billing, outside.pk).get()
    with pytest.raises(PermissionDenied):
        selectors.correction_evidence(accessioner, outside.pk, line_id=line.pk)
    details = receipt_details(viewer_accessioner, outside)
    with pytest.raises(PermissionDenied):
        correct_receipt(**(details | {"actor": accessioner}))
    for changes in (
        {"reason": ""},
        {"unmarked": False},
        {"marking": "Both"},
        {"line_id": line.pk + 1},
        {"marking": MARKING, "unmarked": False, "description": "", "designation": ""},
    ):
        with pytest.raises(ValidationError):
            correct_receipt(**(details | changes))
    revised = correct_receipt(**details)
    commit_checks()
    assert revised.get_deferred_fields() == set(PROTECTED_FIELDS)
    assert revised.actor == viewer_accessioner and revised.previous_id == line.revision_id
    assert revised.reason == REASON and revised.unmarked
    assert selectors.intake_evidence(billing, outside.pk) == (before[0], ((line.pk, revised.pk),))
    original, latest = selectors.receipt_revisions(billing, outside.pk, line.pk)
    assert original["sequence"] == 1 and not original["unmarked"] and latest["unmarked"]
    assert set(original).isdisjoint(PROTECTED_FIELDS)
    audit = str(list(AuditEvent.objects.values("before", "after", "reason")))
    for word in (MARKING.strip(), details["description"], details["designation"]):
        assert word not in audit
    with pytest.raises(ValidationError, match="changed"):
        correct_receipt(**details)
    request = rf.post("/")
    args = dict(request=request, case_id=outside.pk, revision_id=line.revision_id, field="marking")
    request.user = accessioner
    with pytest.raises(PermissionDenied):
        reveal_receipt(**args)
    request.user = viewer_accessioner
    for changes in ({"field": "reason"}, {"case_id": outside.pk + 1}, {"revision_id": True}):
        with pytest.raises(ReceiptRevision.DoesNotExist):
            reveal_receipt(**(args | changes))
    assert not access.noted(request)
    assert reveal_receipt(**args) == MARKING
    [reading] = access.noted(request)
    assert reading.kind == AccessKind.REVEALED and reading.account_id == viewer_accessioner.pk
    assert reading.object_type == "consultations.receiptrevision"
    assert (
        reading.object_id == str(line.revision_id)
        and reading.patient_at_read_id == outside.patient_id
    )


@pytest.mark.confirmation
def test_confirmation_and_closed_history(outside, viewer_accessioner, supervisor, rf):
    actor = viewer_accessioner
    source = source_details(actor, outside)
    receipt = receipt_details(actor, outside)
    cancel(supervisor, outside)
    with pytest.raises(ValidationError):
        correct_source(**source)
    with pytest.raises(ValidationError):
        correct_receipt(**receipt)
    assert not selectors.receipt_lines(actor, outside.pk, active=True).exists()
    [line] = selectors.receipt_lines(actor, outside.pk)
    assert selectors.latest_source(actor, outside.pk).diagnosis == DIAGNOSIS
    request = rf.post("/")
    request.user, request.session = actor, {}
    args = dict(request=request, case_id=outside.pk, revision_id=line.revision_id, field="marking")
    assert reveal_receipt(**args) == MARKING
    request = rf.post("/")
    request.user, request.session = actor, {}
    RevealConfirmationRule.objects.create(pk=1, first_reveal=True)
    assert reveal_receipt(**(args | {"request": request})) is None
    assert not access.noted(request)
