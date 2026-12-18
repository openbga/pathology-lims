"""An attributed arrival with no implied work or invented item."""

from dataclasses import replace

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from cases.models import Case, CaseNumberCounter, Part
from cases.selectors import case_facts, part_rows
from cases.services import PartError, accession_case, accession_receipt
from catalog.selectors import current_revision
from consultations import selectors
from consultations.intake import ItemError
from consultations.models import Consultation, ReceiptLine, ReceiptRevision, SourceRevision
from core.models import AuditEvent
from custody.models import Action, CustodyEvent
from histology.models import Block, Grossing, Slide, SlideKind
from histology.tests.conftest import he as he
from patients.models import Patient
from requisitions.models import Deficiency

from .arrivals import DIAGNOSIS, MARKING, REFERENCE, item
from .arrivals import consultation_args as consultation_args

pytestmark = pytest.mark.django_db


def commit_checks():
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("SET CONSTRAINTS ALL DEFERRED")


def test_only_an_independent_slide(accessioner, consultation_args, supervisor, billing):
    args = consultation_args(received_by=supervisor)
    receipt, created = accession_receipt(actor=accessioner, **args)
    commit_checks()
    assert created
    facts = case_facts(billing, receipt.pk)
    assert facts.consultation_workflow
    assert facts.clinical_diagnosis == "" and facts.submitter_reference == REFERENCE
    [part] = part_rows(billing, receipt.pk)
    assert part.containers is None and not part.has_container_label
    assert (part.site_text, part.procedure, part.fixative) == ("", "", "")
    source = selectors.latest_source(billing, receipt.pk)
    assert source.diagnosis == DIAGNOSIS and source.reference == REFERENCE
    assert source.actor == accessioner and source.sequence == 1
    for key, value in args["consultation"]["party"].items():
        assert getattr(source, key) == value
    [line] = selectors.receipt_lines(billing, receipt.pk, active=True)
    assert line.label == f"{receipt.number}-A-1"
    assert not line.unmarked and line.item_id == line.slide.pk
    assert line.actor == accessioner and line.received_by == supervisor
    assert line.received_at == facts.received_at == args["received_at"]
    assert line.placement.action == Action.PLACED and line.placement.handler == accessioner
    assert line.placement.destination_id == args["consultation"]["location_revision"]
    assert line.placement.previous_id is None and line.received_at < line.placement.occurred_at
    assert line.slide.kind == SlideKind.RECEIVED and line.slide.block_id is None
    assert line.slide.cut_at is line.slide.cut_by_id is line.slide.stain_revision_id is None
    assert line.slide.checked_at is line.slide.stained_at is line.slide.rejected_at is None
    assert not Block.objects.exists() and not Grossing.objects.exists()
    assert selectors.intake_evidence(billing, receipt.pk) == (
        source.pk,
        ((line.pk, line.revision_id),),
    )
    assert line.revisions.get().marking == MARKING
    assert not Deficiency.objects.exists()


def test_mixed_arrival_preserves_distinct_items_and_local_numbers(
    accessioner, consultation_args, he
):
    revision = current_revision(he)
    args = consultation_args(
        parts=[{}, {"site_text": "Example source"}],
        items=[
            item("first", parent_key="a"),
            item("a", "block"),
            item("second", parent_key="a", unmarked=True),
            item("third"),
            item("b", "block"),
            item("fourth", parent_key="b", stain_revision=revision.pk),
            item("c", "tissue", 2, designation="Example designation", description="Example note"),
            item("fifth", group=2, unmarked=True),
        ],
    )
    receipt = accession_case(actor=accessioner, **args)
    commit_checks()
    lines = list(selectors.receipt_lines(accessioner, receipt.pk))
    assert [row.sequence for row in lines] == list(range(1, 9))
    assert [row.label.removeprefix(receipt.number) for row in lines] == [
        "-A1-1",
        "-A1",
        "-A1-2",
        "-A-1",
        "-A2",
        "-A2-1",
        "-B",
        "-B-1",
    ]
    assert [p.containers for p in part_rows(accessioner, receipt.pk)] == [None, 1]
    assert lines[0].slide.block == lines[1].block and lines[2].slide.block == lines[1].block
    assert lines[3].slide.block is None and lines[4].block.received
    assert lines[5].slide.stain_revision_id == revision.pk and lines[5].slide.cut_at is None
    assert lines[6].item_id == lines[6].part_id
    assert CustodyEvent.objects.count() == 8 and ReceiptRevision.objects.count() == 8
    assert all(line.placement.item_id == line.item_id for line in lines)
    assert all(line.placement.kind == line.material_kind for line in lines)
    assert ReceiptRevision.objects.filter(unmarked=True, marking="").count() == 2
    audit = str(list(AuditEvent.objects.values("before", "after", "reason")))
    for value in (MARKING.strip(), "Example designation", "Example note", "outside wording"):
        assert value not in audit


def test_part_letters_do_not_require_a_block_or_container(accessioner, consultation_args):
    args = consultation_args(parts=[{}] * 27, items=[item(str(n), group=n) for n in range(1, 28)])
    receipt = accession_case(actor=accessioner, **args)
    commit_checks()
    labels = [line.label for line in selectors.receipt_lines(accessioner, receipt.pk)]
    assert labels[-2:] == [f"{receipt.number}-Z-1", f"{receipt.number}-AA-1"]


def test_file_error_rolls_back_everything(accessioner, consultation_args, female):
    file = inspect_bytes("invented.txt", b"Synthetic requisition")
    before = (Patient.objects.count(), AuditEvent.objects.count())
    args = consultation_args(
        patient=None,
        new_patient={"sex": female, "family_name": "Example"},
        files=[file, replace(file, data=b"")],
    )
    with pytest.raises(ValidationError):
        accession_case(actor=accessioner, **args)
    assert (Patient.objects.count(), AuditEvent.objects.count()) == before
    for model in (
        CaseNumberCounter,
        Case,
        Part,
        Consultation,
        SourceRevision,
        ReceiptLine,
        ReceiptRevision,
        CustodyEvent,
        Slide,
        Attachment,
    ):
        assert not model.objects.exists()


@pytest.mark.parametrize(
    "items",
    [
        [item(kind="other")],
        [item(group=True)],
        [item(group=2)],
        [item(parent_key="none")],
        [item(marking="")],
        [item(marking=" ", unmarked=True)],
        [item(unmarked=1)],
        [item(marking="x", unmarked=True)],
        [item(key="")],
        [item("a"), item("a")],
        [item("t", "tissue"), item("u", "tissue")],
        [item("b", "block", parent_key="c")],
        [item(extra=True)],
    ],
)
def test_invalid_row_is_indexed_and_refused(accessioner, consultation_args, items):
    with pytest.raises(ItemError) as exc:
        accession_case(actor=accessioner, **consultation_args(items=items))
    assert exc.value.index == len(items) - 1
    assert not CaseNumberCounter.objects.exists()


def test_no_empty_or_invented_groups(accessioner, consultation_args):
    for parts in ([{}, {}], [{"container_label": MARKING}], [{"containers": 1}], [{"pieces": 2}]):
        with pytest.raises(PartError):
            accession_case(actor=accessioner, **consultation_args(parts=parts))
    with pytest.raises(ItemError):
        accession_case(
            actor=accessioner,
            **consultation_args(
                parts=[{}, {}], items=[item("a", "block"), item("b", group=2, parent_key="a")]
            ),
        )
    with pytest.raises(ValidationError):
        accession_case(actor=accessioner, **consultation_args(items=[]))
    assert not CaseNumberCounter.objects.exists()


def test_only_accessioners_can_record(consultation_args, billing, make_user, referring_lab):
    for actor in (billing, make_user("portal", client=referring_lab)):
        with pytest.raises(PermissionDenied):
            accession_case(actor=actor, **consultation_args())
    assert not Consultation.objects.exists()
