"""Every change of the later workflows is in the report of the patient its case had at the time:
archive, retention, billing, coding, other systems, second review, registry and outbound work.
Synthetic data only."""

import datetime

import pytest
from django.utils import timezone

from access_review import selectors, services
from access_review.models import Finding
from archive import disposals, loans
from archive import services as archive
from archive.models import Condition
from archive.tests.conftest import authorizer as authorizer
from archive.tests.conftest import box as box
from archive.tests.conftest import due_rules as due_rules
from archive.tests.conftest import other_box as other_box
from billing import charges
from billing.services import record_details
from billing.tests.conftest import biller as biller
from billing.tests.conftest import viewer_biller as viewer_biller
from cases.days import laboratory_date
from cases.models import Case
from cases.services import accession_case
from cases.tests.issued import cancel_case
from cases.tests.test_patient_merges import duplicate as duplicate
from cases.tests.test_patient_merges import merge
from clients.models import IdentifierScheme
from codes.coding import add_site_code, remove_code
from codes.tests.coding_fixtures import *  # noqa: F403 - the report fixtures and a code system
from codes.tests.coding_fixtures import concept
from core.models import AccessKind, AuditEvent
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from external_systems import services as systems
from histology.models import Block, block_label, slide_label
from histology.services import gross_part
from outbound import outbox
from outbound import services as outbound
from outbound.tests.conftest import administrator as administrator
from outbound.tests.conftest import root as root
from outbound.tests.conftest import target as target
from patients.models import Patient
from reportable import services as registry
from reportable.models import QueuedReport, RuleKind
from reports.tests.amendments import amendment
from reports.tests.conftest import sign
from retention.services import create_rule, place_hold, release_hold
from signout.tests.test_second_review import ask, close, reply

from .test_activity import read
from .test_merges import entries
from .test_pages import main, url
from .test_signing import form_for

pytestmark = pytest.mark.django_db
PRIVATE = "Synthetic private wording"
ADDRESS = "https://images.example.org/viewer/?id=private-42"
VALUE = "PRIVATE-ORDER-0042"


@pytest.fixture
def received():
    """Ten days ago, so material kept one day from collection is due for disposal."""
    return timezone.now() - datetime.timedelta(days=10)


def today():
    return laboratory_date(timezone.now())


def changes(*prefixes):
    """The changes recorded so far to records of these applications or types."""
    return {
        ("change", str(event.pk)): event
        for event in AuditEvent.objects.all()
        if event.object_type.startswith(prefixes)
    }


def add_line(actor, case, code="ZZ-1"):
    return charges.add_line(
        actor=actor,
        case_id=case.pk,
        code=code,
        description=PRIVATE,
        units=1,
        component="",
        service_date=today(),
        reason=PRIVATE,
    )


def again(event, at, **fields):
    """The same change as if it had been recorded at exactly `at`."""
    values = {
        name: getattr(event, name)
        for name in ("actor", "action", "object_type", "object_id", "before", "after")
    }
    made = AuditEvent.objects.create(**values | {"occurred_at": at} | fields)
    return "change", str(made.pk)


def test_changes_on_an_open_case_stay_with_each_patient_across_a_move_and_a_merge(
    reader,
    slide_case,
    supervisor,
    accessioner,
    histotechnologist,
    administrator,
    viewer_biller,
    signer,
    pathologist_two,
    codes_loaded,
    patient,
    other_patient,
    duplicate,
):
    case, slide = slide_case
    part = case.parts.get()
    system = systems.create_system(
        actor=administrator, name="Image archive", address="https://images.example.org/viewer/"
    )
    scheme = IdentifierScheme.objects.create(kind="case", code="ORDER", name="Order number")
    kinds = (
        "billing.billingdetails",
        "billing.chargeline",
        "codes.codedvalue",
        "external_systems.caseidentifier",
        "external_systems.slideimage",
        "retention.retentionhold",
        "signout.secondreview",
    )

    hold = place_hold(actor=supervisor, case_id=case.pk, reason=PRIVATE)
    details = record_details(
        actor=viewer_biller, case_id=case.pk, expected_revision=0, payer=PRIVATE
    )
    line = add_line(viewer_biller, case)
    code = add_site_code(
        actor=accessioner,
        case_id=case.pk,
        part_id=part.pk,
        concept_id=concept(codes_loaded, "X-1").pk,
    )
    image = systems.add_image(
        actor=histotechnologist,
        case_id=case.pk,
        slide_id=slide.pk,
        system_id=system.pk,
        address=ADDRESS,
    )
    number = systems.add_identifier(
        actor=accessioner, case_id=case.pk, system_id=system.pk, scheme_id=scheme.pk, value=VALUE
    )
    review = ask(signer, case, pathologist_two, [part.pk], question=PRIVATE)
    first = changes(*kinds)
    assert len(first) == 7

    moved = move(supervisor, case.pk, other_patient)
    record_details(
        actor=viewer_biller,
        case_id=case.pk,
        expected_revision=details.revision,
        reason=PRIVATE,
        bill_to="client",
    )
    charges.review_lines(actor=viewer_biller, case_id=case.pk, line_ids=[line.pk])
    remove_code(actor=accessioner, case_id=case.pk, value_id=code.pk, reason=PRIVATE)
    systems.remove_image(
        actor=histotechnologist, case_id=case.pk, image_id=image.pk, reason=PRIVATE
    )
    reply(pathologist_two, review, text=PRIVATE)
    middle = changes(*kinds).keys() - first.keys()
    assert len(middle) == 5

    merge(supervisor, duplicate, other_patient)
    release_hold(actor=supervisor, case_id=case.pk, hold_id=hold.pk, reason=PRIVATE)
    charges.void_line(actor=viewer_biller, case_id=case.pk, line_id=line.pk, reason=PRIVATE)
    systems.remove_identifier(
        actor=accessioner, case_id=case.pk, identifier_id=number.pk, reason=PRIVATE
    )
    close(signer, review, "resolved", note=PRIVATE)
    last = changes(*kinds).keys() - first.keys() - middle
    assert len(last) == 4

    everything = first.keys() | middle | last
    listed = entries(reader)
    for owner, expected in ((patient, first.keys()), (other_patient, middle), (duplicate, last)):
        report = entries(reader, patient=owner.pk, source="change")
        assert report.keys() & everything == expected
        for key in expected:
            assert (report[key]["case_id"], report[key]["case_number"]) == (case.pk, case.number)
            assert report[key]["patient"]["pk"] == owner.pk and report[key]["inferred"]
            assert listed[key] == report[key]
        for secret in (PRIVATE, ADDRESS, VALUE, "X-1", "ZZ-1", owner.family_name):
            assert secret not in str(report)

    # A change at exactly the move's time has no certain side. Nobody's report claims it.
    [added] = [event for event in first.values() if event.action == "chargeline.added"]
    tied = again(added, moved.recorded_at)
    assert entries(reader)[tied]["patient"] is None
    assert entries(reader)[tied]["case_number"] == case.number
    for owner in (patient, other_patient, duplicate):
        assert tied not in entries(reader, patient=owner.pk)


def test_reads_of_these_records_keep_the_links_they_had(
    reader, case, patient, viewer_biller, supervisor
):
    details = record_details(
        actor=viewer_biller, case_id=case.pk, expected_revision=0, payer=PRIVATE
    )
    hold = place_hold(actor=supervisor, case_id=case.pk, reason=PRIVATE)
    revealed = read(viewer_biller, details, kind=AccessKind.REVEALED, patient_at_read_id=patient.pk)
    unlinked = read(supervisor, hold)
    listed = entries(reader, source="read")
    assert listed[("read", str(revealed.pk))]["patient"]["pk"] == patient.pk
    assert listed[("read", str(revealed.pk))]["case_id"] is None
    row = listed[("read", str(unlinked.pk))]
    assert row["patient"] is None and row["case_id"] is None


def test_archive_registry_and_outbound_work_on_a_signed_case_follows_the_signed_case(
    reader,
    slide_case,
    signer,
    supervisor,
    administrator,
    histotechnologist,
    patient,
    duplicate,
    box,
    other_box,
    target,
    renderer,
):
    case, slide = slide_case
    tumors = registry.create_list(actor=supervisor, registry="Invented registry", source=PRIVATE)
    registry.add_rules(
        actor=supervisor,
        list_id=tumors.pk,
        kind=RuleKind.TEXT,
        system_id=None,
        values="dermatofibroma",
    )
    version = sign(signer, case)
    # The case is closed: a merge leaves it with the record that is merged away.
    merge(supervisor, duplicate, patient)
    block = Block.objects.get(part__case=case)
    block_id = block_label(case.number, block.part.designator, block.number)
    slide_id = slide_label(case.number, block.part.designator, block.number, slide.number)

    archive.file_item(actor=histotechnologist, box_id=box.pk, identifier=block_id)
    filed = archive.file_item(actor=histotechnologist, box_id=other_box.pk, identifier=block_id)
    archive.remove_item(
        actor=histotechnologist, box_id=other_box.pk, filing_id=filed.filing.pk, reason=PRIVATE
    )
    archive.file_item(actor=histotechnologist, box_id=box.pk, identifier=slide_id)

    def request():
        return loans.request_loan(
            actor=histotechnologist,
            case_number=case.number,
            requester=PRIVATE,
            purpose=PRIVATE,
            needed_by=today(),
        )

    dropped, loan = request(), request()
    loans.cancel_loan(
        actor=histotechnologist, loan_id=dropped.pk, expected_revision=1, reason=PRIVATE
    )
    loans.authorize_loan(
        actor=histotechnologist,
        loan_id=loan.pk,
        expected_revision=1,
        borrower=PRIVATE,
        authorization=PRIVATE,
        due_on=today(),
    )
    for identifier in (block_id, slide_id):
        loans.send_item(actor=histotechnologist, loan_id=loan.pk, identifier=identifier)
        loans.return_item(
            actor=histotechnologist,
            loan_id=loan.pk,
            identifier=identifier,
            condition=Condition.AS_SENT,
        )

    entry = QueuedReport.objects.get()
    registry.record_not_reportable(actor=supervisor, entry_id=entry.pk, reason=PRIVATE)
    registry.return_to_queue(actor=supervisor, entry_id=entry.pk, reason=PRIVATE)
    outbox.deliver_due()
    outbound.resend(actor=administrator, message_id=target.messages.get().pk, reason=PRIVATE)
    amendment(signer, case, version)
    later = QueuedReport.objects.exclude(pk=entry.pk).get()
    registry.record_reported(
        actor=supervisor, entry_id=later.pk, reported_on=today(), method=PRIVATE
    )

    made = changes(
        "archive.filing", "archive.loan", "outbound.outboundmessage", "reportable.queuedreport"
    )
    assert {event.action for event in made.values()} == {
        "archive.item_filed",
        "archive.item_removed",
        "archive.loan_requested",
        "archive.loan_authorized",
        "archive.loan_cancelled",
        "archive.loan_item_sent",
        "archive.loan_item_returned",
        "outbound_message.sent",
        "outbound_message.resent",
        "reportable_case.queued",
        "reportable_case.replaced",
        "reportable_case.reported",
        "reportable_case.not_reportable",
        "reportable_case.returned",
    }
    report = entries(reader, patient=patient.pk)
    assert made.keys() <= report.keys()
    for key in made:
        assert report[key]["case_number"] == case.number
        assert report[key]["patient"]["pk"] == patient.pk and not report[key]["inferred"]
    assert PRIVATE not in str(report)
    assert not made.keys() & entries(reader, patient=duplicate.pk).keys()


@pytest.fixture
def three_cases(accessioner, accession_args, assistant, punch, formalin, other_patient):
    """Two cases of the invented patient and one of another, each with a block."""
    made = []
    for changed in ({}, {}, {"patient": other_patient}):
        case = accession_case(
            actor=accessioner,
            **accession_args(
                parts=[{"site_text": "Skin, back", "procedure": punch, "fixative": formalin}],
                **changed,
            ),
        )
        gross_part(
            actor=assistant,
            case_id=case.pk,
            part_id=case.parts.get().pk,
            description="Received in formalin, an ellipse 12 mm.",
            submission="entire",
            tissue_kept=False,
            blocks=["Bisected"],
        )
        made.append(case)
    return made


def test_a_disposal_is_once_in_each_patients_report_with_that_patients_cases_only(
    client,
    reader,
    three_cases,
    accessioner,
    authorizer,
    histotechnologist,
    due_rules,
    patient,
    other_patient,
    duplicate,
):
    for case in three_cases:
        case.refresh_from_db()
        cancel_case(
            actor=accessioner,
            case_id=case.pk,
            expected_revision=case.revision,
            expected_patient=case.patient_id,
            reason="Registered twice.",
        )
    first, second, third = three_cases
    ids = [case.pk for case in three_cases]
    dropped = disposals.authorize_disposal(actor=authorizer, case_ids=ids, method=PRIVATE)
    disposals.cancel_disposal(
        actor=authorizer, disposal_id=dropped.pk, expected_revision=1, reason=PRIVATE
    )
    disposal = disposals.authorize_disposal(actor=authorizer, case_ids=ids, method=PRIVATE)
    disposals.record_disposal(
        actor=histotechnologist, disposal_id=disposal.pk, expected_revision=1, disposed_on=today()
    )
    made = changes("archive.disposal")
    assert len(made) == 4
    listed = entries(reader)
    mine = entries(reader, patient=patient.pk)
    theirs = entries(reader, patient=other_patient.pk)
    for key in made:
        row = listed[key]
        assert row["case_count"] == 3 and "cases" not in row
        assert row["case_id"] is None and row["patient"] is None
        assert [item["number"] for item in mine[key]["cases"]] == [first.number, second.number]
        assert [item["number"] for item in theirs[key]["cases"]] == [third.number]
        assert third.number not in str(mine[key]) and first.number not in str(theirs[key])
        assert mine[key]["patient"]["pk"] == patient.pk and not mine[key]["inferred"]
        assert "case_count" not in mine[key]
    assert not made.keys() & entries(reader, patient=duplicate.pk).keys()
    assert PRIVATE not in str(listed)

    client.force_login(reader)
    page = main(client.get(url("workspace"), {"record_type": "archive.disposal"}))
    assert page.count(b"3 cases") == 8  # each entry's record and patient
    page = main(client.get(url("patient", patient.pk), {"record_type": "archive.disposal"}))
    assert first.number.encode() in page and second.number.encode() in page
    assert third.number.encode() not in page and b"3 cases" not in page


def test_a_disposal_of_slides_alone_names_their_case(
    reader, slide_case, accessioner, authorizer, supervisor, patient
):
    create_rule(
        actor=supervisor,
        item_type="histology_slide",
        amount=1,
        unit="days",
        starts_from="collection",
        source=PRIVATE,
    )
    case = Case.objects.get(pk=slide_case[0].pk)
    cancel_case(
        actor=accessioner,
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=case.patient_id,
        reason="Registered twice.",
    )
    disposal = disposals.authorize_disposal(actor=authorizer, case_ids=[case.pk], method=PRIVATE)
    assert set(disposal.items.values_list("block_id", "slide_id")) == {(None, slide_case[1].pk)}
    [key] = changes("archive.disposal")
    assert [c["number"] for c in entries(reader, patient=patient.pk)[key]["cases"]] == [case.number]
    assert entries(reader)[key]["case_count"] == 1


def test_an_export_names_the_cases_a_patient_had_when_it_was_made(
    client, reader, three_cases, viewer_biller, supervisor, patient, other_patient, monkeypatch
):
    first, second, third = three_cases
    for case in three_cases:
        for code in ("ZZ-1", "ZZ-2"):
            line = add_line(viewer_biller, case, code)
            charges.review_lines(actor=viewer_biller, case_id=case.pk, line_ids=[line.pk])
    charges.export_lines(actor=viewer_biller, period_from=today(), period_to=today())
    [(key, event)] = changes("billing.chargeexport").items()
    before = entries(reader, patient=patient.pk)[key]
    assert not before["inferred"]

    client.force_login(reader)
    scope = "?record_type=billing.chargeexport"
    address, data, facts = form_for(client, url("patient", patient.pk) + scope)
    held = {}
    share_lock = services.share_lock
    with monkeypatch.context() as patch:
        patch.setattr(
            services,
            "share_lock",
            lambda model, keys: held.setdefault(model, share_lock(model, keys)),
        )
        assert client.post(address, data).status_code == 302
    # The patient's own cases are held while signing. The other patient's case is not.
    assert held[Case] == sorted((first.pk, second.pk)) and held[Patient] == [patient.pk]
    assert facts["rows"] == [before]
    stale_address, stale, _ = form_for(client, url("patient", patient.pk) + scope)

    moved = move(supervisor, second.pk, other_patient)
    mine = entries(reader, patient=patient.pk)[key]
    theirs = entries(reader, patient=other_patient.pk)[key]
    assert [item["number"] for item in mine["cases"]] == [first.number, second.number]
    assert mine["inferred"]  # the second case has another patient today
    assert [item["number"] for item in theirs["cases"]] == [third.number]
    assert not theirs["inferred"]
    assert entries(reader)[key]["case_count"] == 3
    # The entry reads otherwise now, so the selection shown before is not signed. The review
    # signed earlier keeps what its page showed.
    refused = client.post(stale_address, stale)
    assert refused.status_code == 200 and b"The selection changed" in main(refused)
    saved = Finding.objects.get()
    assert selectors.signed_facts(reader, saved)["rows"] == [before]
    signed = main(client.get(url("finding", saved.pk)))
    assert first.number.encode() in signed and second.number.encode() in signed
    assert b"From case history" not in signed

    tied = again(event, moved.recorded_at)
    assert [c["number"] for c in entries(reader, patient=patient.pk)[tied]["cases"]] == [
        first.number
    ]
    assert [c["number"] for c in entries(reader, patient=other_patient.pk)[tied]["cases"]] == [
        third.number
    ]
    assert Case.objects.get(pk=second.pk).patient_id == other_patient.pk


def test_an_action_starts_with_the_name_of_its_record():
    assert selectors._action("chargeline.added", "billing.chargeline") == "Charge line added"
    assert selectors._action("second_review.asked", "signout.secondreview") == "Second review asked"
    assert selectors._action("processing.ended", "processing.end") == "Processing ended"
    assert selectors._action("part.added", "cases.part") == "Part added"
