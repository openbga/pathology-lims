"""The database protects an outside inventory even outside the application writers."""

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction

from cases import corrections
from cases.models import Case, CaseCorrection, CaseNumberCounter
from cases.services import accession_case
from catalog.models import CaseKind, CaseType
from catalog.services import CONSULTATION_FIXED
from catalog.tests.kinds import CASE_TYPE
from consultations import intake
from consultations.models import Consultation, ReceiptLine, ReceiptRevision, SourceRevision
from core.models import AuditEvent
from custody.models import CustodyEvent
from histology.models import Block, Slide, SlideKind

from .arrivals import REFERENCE
from .arrivals import consultation_args as consultation_args
from .test_intake import commit_checks

pytestmark = pytest.mark.django_db


@pytest.fixture
def arrived(accessioner, consultation_args):
    receipt = accession_case(actor=accessioner, **consultation_args())
    commit_checks()
    return Case.objects.get(pk=receipt.pk)


def test_a_marked_type_keeps_its_kind_before_signing(arrived, supervisor):
    selected = arrived.case_type
    with pytest.raises(ValidationError) as error:
        CASE_TYPE.change(supervisor, selected, kind=CaseKind.SURGICAL)
    assert error.value.message_dict == {"kind": [CONSULTATION_FIXED]}
    with pytest.raises(IntegrityError, match="outside material"), transaction.atomic():
        CaseType.objects.filter(pk=selected.pk).update(kind=CaseKind.SURGICAL)
    retired = CASE_TYPE.change(supervisor, selected, name="Retired example", is_active=False)
    assert retired.kind == CaseKind.CONSULTATION and not retired.is_active


def test_recorded_facts_are_append_only(arrived):
    with connection.cursor() as cursor:
        for model in (Consultation, SourceRevision, ReceiptLine, ReceiptRevision):
            table = model._meta.db_table
            key = model._meta.pk.column
            for statement in (f"UPDATE {table} SET {key} = {key}", f"DELETE FROM {table}"):
                with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
                    cursor.execute(statement)
            assert model.objects.count() == 1


@pytest.mark.parametrize(
    "missing",
    [
        "source",
        "transcription",
        "consultation.source",
        "consultation.received",
        "consultation.transcribed",
    ],
)
def test_missing_provenance_or_audit_rolls_back_an_arrival(
    accessioner, consultation_args, monkeypatch, missing
):
    record = intake.record_event
    if missing == "source":
        monkeypatch.setattr(intake, "save_source", lambda *args, **kwargs: None)
    elif missing == "transcription":
        monkeypatch.setattr(intake, "save_transcription", lambda *args, **kwargs: None)
    else:

        def incomplete(**kwargs):
            if kwargs["action"] != missing:
                record(**kwargs)

        monkeypatch.setattr(intake, "record_event", incomplete)
    history = AuditEvent.objects.count()
    with (
        pytest.raises(IntegrityError, match="source|original item|exact fresh event"),
        transaction.atomic(),
    ):
        accession_case(actor=accessioner, **consultation_args())
        commit_checks()
    assert AuditEvent.objects.count() == history
    assert not CaseNumberCounter.objects.exists() and not Case.objects.exists()
    assert not CustodyEvent.objects.exists() and not Consultation.objects.exists()


def test_an_unpaired_order_edit_fails_even_with_case_history(arrived, accessioner):
    before = corrections._case_values(arrived)
    arrived.submitter_reference = "Alternative"
    with pytest.raises(IntegrityError, match="reviewed source"), transaction.atomic():
        corrections._save_details(
            accessioner,
            arrived,
            before,
            corrections._case_values(arrived),
            ["submitter_reference"],
            "Synthetic change.",
        )
        commit_checks()
    assert not CaseCorrection.objects.exists()
    arrived.refresh_from_db()
    assert arrived.submitter_reference == REFERENCE and arrived.revision == 1


def test_a_receipt_correction_requires_the_grant_and_ordered_history(
    arrived, accessioner, viewer_accessioner
):
    first = ReceiptRevision.objects.get()
    fields = dict(
        actor=viewer_accessioner,
        line=first.line,
        previous=first,
        sequence=2,
        marking="Second",
        unmarked=False,
        reason="Synthetic correction.",
    )
    for change, message in (
        ({"actor": accessioner}, "patient information"),
        ({"sequence": 3}, "in order"),
        ({"previous": None}, "in order"),
        ({"reason": "  "}, "in order"),
        ({"marking": first.marking}, "in order"),
        ({"marking": ""}, "marking_explicit"),
    ):
        with pytest.raises(IntegrityError, match=message), transaction.atomic():
            ReceiptRevision.objects.create(**(fields | change))
    with pytest.raises(IntegrityError, match="exact fresh event"), transaction.atomic():
        ReceiptRevision.objects.create(**fields)
        commit_checks()
    assert ReceiptRevision.objects.get() == first


def test_cannot_register_an_orphan_or_add_a_container(arrived, accessioner):
    part = arrived.parts.get()
    with pytest.raises(IntegrityError, match="receipt"), transaction.atomic():
        Block.objects.create(
            part=part, number=1, received=True, content_note="", created_by=accessioner
        )
        commit_checks()
    with pytest.raises(IntegrityError, match="receipt"), transaction.atomic():
        Slide.objects.create(part=part, number=2, kind=SlideKind.RECEIVED, cut_at=None)
        commit_checks()
    with pytest.raises(IntegrityError, match="original container"), transaction.atomic():
        arrived.parts.update(containers=1)
    assert not Block.objects.exists() and Slide.objects.count() == 1
