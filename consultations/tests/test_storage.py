"""Storage, old-writer compatibility, and upgrade boundaries."""

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from cases.models import Case, Part
from cases.services import accession_case
from consultations.models import Consultation
from histology.models import Block, Slide, SlideKind

pytestmark = pytest.mark.django_db


def test_ordinary_cases_keep_their_required_material_and_origin(accessioner, accession_args):
    identifier = accession_case(actor=accessioner, **accession_args())
    case = Case.objects.get(pk=identifier.pk)
    part = case.parts.get()
    assert not Consultation.objects.filter(case=case).exists()
    with pytest.raises(IntegrityError, match="Only a new accession"), transaction.atomic():
        Consultation.objects.create(case=case)
    for field in ("procedure", "fixative", "containers"):
        row = accession_args()["parts"][0] | {field: None}
        with pytest.raises(IntegrityError, match="requires a count"), transaction.atomic():
            Part.objects.create(
                case=case, sequence=2, designator="B", created_by=accessioner, **row
            )
    # A previous writer still omits the new column.
    with connection.cursor() as cursor:
        cursor.execute(
            """INSERT INTO histology_block
               (part_id, number, content_note, created_at, created_by_id,
                revision, withdrawn_reason)
               VALUES (%s, 1, 'Example', now(), %s, 1, '')""",
            [part.pk, accessioner.pk],
        )
    assert not Block.objects.get().received
    with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
        Block.objects.update(received=True, content_note="")
    with pytest.raises(IntegrityError, match="block_content_given"), transaction.atomic():
        Block.objects.create(part=part, number=2, created_by=accessioner, content_note="")
    with pytest.raises(IntegrityError, match="slide_cut_only_locally"), transaction.atomic():
        Slide.objects.create(part=part, number=1, kind=SlideKind.RECEIVED, cut_by=accessioner)
    with pytest.raises(IntegrityError, match="slide_cut_only_locally"), transaction.atomic():
        Slide.objects.create(
            part=part, block=Block.objects.get(), number=1, kind=SlideKind.UNSTAINED, cut_at=None
        )
    with pytest.raises(IntegrityError, match="Only a new consultation"), transaction.atomic():
        Slide.objects.create(part=part, number=1, kind=SlideKind.RECEIVED, cut_at=None)
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
