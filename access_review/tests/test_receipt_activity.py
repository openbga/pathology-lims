"""A paper receipt's change belongs to the case the receipt was matched to at that change, never to
its match today. Synthetic data only."""

import pytest

from access_review import services as signing
from cases.models import Case
from cases.services import accession_case
from cases.tests.test_patient_merges import duplicate as duplicate
from core.models import AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from outages import services
from outages.models import PaperReceipt
from outages.tests.conftest import act as act
from outages.tests.conftest import enter as enter
from outages.tests.conftest import outage as outage
from outages.tests.conftest import start as start
from patients.models import Patient

from .test_merges import entries
from .test_pages import main, url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
REASON = "Synthetic private reason"
RECEIPT = "outages.paperreceipt"


@pytest.fixture
def new_case(accessioner, accession_args):
    return lambda patient: accession_case(actor=accessioner, **accession_args(patient=patient))


@pytest.fixture
def match(act, accessioner):
    """Match the receipt to a case, or undo its match, and give the entry of that change."""

    def run(receipt, case=None):
        known = set(AuditEvent.objects.values_list("pk", flat=True))
        number = case.number if case else ""
        first = receipt.changes.count() == 1
        act(
            services.match_receipt,
            accessioner,
            receipt,
            case_number=number,
            reason="" if first else REASON,
        )
        [event] = AuditEvent.objects.exclude(pk__in=known)
        return "change", str(event.pk)

    return run


def entered(receipt):
    event = AuditEvent.objects.get(action="paper_receipt.entered", object_id=str(receipt.pk))
    return "change", str(event.pk)


def test_each_change_of_a_receipt_belongs_to_its_match_at_that_change(
    client,
    reader,
    supervisor,
    accessioner,
    histotechnologist,
    start,
    enter,
    act,
    match,
    new_case,
    patient,
    other_patient,
    duplicate,
):
    first, second, third = new_case(patient), new_case(patient), new_case(other_patient)
    receipt = enter()
    opened = entered(receipt)
    matched = match(receipt, first)
    act(
        services.correct_receipt,
        accessioner,
        receipt,
        number="T-009",
        received_by=histotechnologist.pk,
        received_at=start,
        reason=REASON,
    )
    corrected = AuditEvent.objects.get(action="paper_receipt.details")
    corrected = ("change", str(corrected.pk))
    same = match(receipt, second)  # another case of the same patient
    across = match(receipt, third)
    undone = match(receipt)
    left_out = act(services.record_without_case, supervisor, receipt, on_log=False, reason=REASON)
    without = AuditEvent.objects.get(action="paper_receipt.not_on_log")
    without = ("change", str(without.pk))
    assert left_out.case_id is None

    listed = entries(reader)
    mine, theirs = entries(reader, patient=patient.pk), entries(reader, patient=other_patient.pk)
    for key in (opened, without):
        assert listed[key]["case_id"] is None and listed[key]["patient"] is None
        assert key not in mine and key not in theirs
    assert {matched, corrected, same, across} <= mine.keys() and undone not in mine
    assert {across, undone} <= theirs.keys()
    assert not {matched, corrected, same} & theirs.keys()
    assert mine[matched]["case_number"] == mine[corrected]["case_number"] == first.number
    assert "peer_case_number" not in mine[matched]
    # Both cases are the same patient's: one entry that names the patient once.
    assert mine[same]["case_number"] == second.number
    assert mine[same]["peer_case_number"] == first.number
    assert mine[same]["patient"]["pk"] == patient.pk and mine[same]["peer_case_patient"] is None
    assert not mine[same]["peer_case_unknown"]
    # Two patients: the same entry is in both reports.
    assert mine[across] == theirs[across] == listed[across]
    assert mine[across]["case_number"] == third.number
    assert mine[across]["patient"]["pk"] == other_patient.pk
    assert mine[across]["peer_case_number"] == second.number
    assert mine[across]["peer_case_patient"]["pk"] == patient.pk
    assert mine[across]["previous"] is None
    assert theirs[undone]["case_number"] == third.number
    assert not any(row["inferred"] for row in listed.values())
    assert REASON not in str(listed) and "T-009" not in str(listed)

    # A case that moves later leaves each entry with the patient of that time.
    move(supervisor, second.pk, duplicate)
    mine = entries(reader, patient=patient.pk)
    assert {matched, corrected, same, across} <= mine.keys()
    assert mine[same]["inferred"] and not mine[matched]["inferred"]
    # Only the case of the earlier match moved, so only that patient is worked out.
    assert mine[across]["peer_case_inferred"] and not mine[across]["inferred"]
    assert not mine[matched].get("peer_case_inferred")
    moved = entries(reader, patient=duplicate.pk)
    assert not {opened, matched, corrected, same, across, undone, without} & moved.keys()

    client.force_login(reader)
    page = main(client.get(url("patient", patient.pk), {"record_type": "outages.paperreceipt"}))
    assert f"Earlier match {second.number}".encode() in page
    assert b"Earlier match patient" in page and b"From case history" in page
    page = main(client.get(url("patient", other_patient.pk), {"record_type": RECEIPT}))
    assert page.count(b"From case history") == 1  # beside the earlier match's patient

    # Both matches were the same patient's, named once. The earlier one can still be worked out.
    assert b"Earlier match from case history" not in page
    move(supervisor, first.pk, duplicate)
    row = entries(reader, patient=patient.pk)[same]
    assert row["peer_case_inferred"] and row["peer_case_patient"] is None
    page = main(client.get(url("patient", patient.pk), {"record_type": RECEIPT}))
    assert page.count(b"Earlier match from case history") == 1


def test_signing_holds_both_matches_and_their_patients(
    client, reader, enter, match, new_case, patient, other_patient, monkeypatch
):
    first, second = new_case(patient), new_case(other_patient)
    receipt = enter()
    match(receipt, first)
    across = match(receipt, second)
    held = {}
    share_lock = signing.share_lock

    def observe(model, keys):
        held[model] = share_lock(model, keys)
        return held[model]

    monkeypatch.setattr(signing, "share_lock", observe)
    client.force_login(reader)
    address, data, facts = form_for(
        client, url("patient", other_patient.pk) + f"?record_type={RECEIPT}"
    )
    assert [("change", row["id"]) for row in facts["rows"]] == [across]
    assert client.post(address, data).status_code == 302
    assert held[Patient] == sorted((patient.pk, other_patient.pk))
    assert held[Case] == sorted((first.pk, second.pk))


def test_an_uncertain_earlier_match_is_said_and_claims_no_patient(
    client, reader, supervisor, enter, match, new_case, patient, other_patient, duplicate
):
    first, second = new_case(patient), new_case(other_patient)
    receipt = enter()
    match(receipt, first)
    across = match(receipt, second)
    event = AuditEvent.objects.get(pk=across[1])
    facts = dict(
        actor=event.actor,
        action=event.action,
        object_type=event.object_type,
        object_id=event.object_id,
    )
    left = move(supervisor, first.pk, duplicate)
    tie = AuditEvent.objects.create(
        **facts, before=event.before, after=event.after, occurred_at=left.recorded_at
    )
    joined = move(supervisor, second.pk, duplicate)
    other_tie = AuditEvent.objects.create(
        **facts, before=event.before, after=event.after, occurred_at=joined.recorded_at
    )
    listed = entries(reader)
    row = listed[("change", str(tie.pk))]
    assert row["patient"]["pk"] == other_patient.pk
    assert row["peer_case_patient"] is None and row["peer_case_unknown"]
    assert not row["peer_case_inferred"]
    # The new match is the uncertain one here. The earlier case had moved by then.
    row = listed[("change", str(other_tie.pk))]
    assert row["patient"] is None and row["peer_case_patient"]["pk"] == duplicate.pk
    assert ("change", str(tie.pk)) not in entries(reader, patient=patient.pk)
    assert ("change", str(other_tie.pk)) in entries(reader, patient=duplicate.pk)
    assert ("change", str(other_tie.pk)) not in entries(reader, patient=other_patient.pk)
    client.force_login(reader)
    page = main(client.get(url("workspace"), {"record_type": "outages.paperreceipt"}))
    assert b"Earlier match patient unknown" in page and b"Unknown" in page


@pytest.mark.parametrize("named", ["another", "2.5", str(2**63), "", None, {"id": 1}])
def test_an_entry_naming_a_case_the_receipt_never_had_claims_no_patient(
    reader, accessioner, enter, new_case, patient, named
):
    receipt = enter()
    case = new_case(patient)
    event = AuditEvent.objects.create(
        actor=accessioner,
        action="paper_receipt.matched",
        object_type=PaperReceipt._meta.label_lower,
        object_id=str(receipt.pk),
        before={"case": case.pk if named == "another" else named},
        after={"case": case.pk if named == "another" else named},
    )
    key = ("change", str(event.pk))
    row = entries(reader)[key]
    assert row["case_id"] is None and row["patient"] is None
    assert key not in entries(reader, patient=patient.pk)
