"""Only an accession after activation opens the inventory, including for a reused type."""

from importlib import import_module
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from cases.models import Case, CaseNumberCounter, Part
from cases.numbering import take_number
from cases.services import accession_case as receive
from catalog.models import CaseKind, CaseType
from catalog.services import SIGNED_KIND_FIXED
from catalog.tests.kinds import CASE_TYPE
from consultations.models import Consultation, ReceiptLine
from consultations.selectors import is_consultation
from core.models import AuditEvent, SignOff
from reports.models import ReportFile, ReportVersion
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403 - synthetic signing fixtures
from reports.tests.conftest import sign
from reports.tests.gynecology_helpers import before_remote_sites
from reports.tests.test_review_round1_storage import archive, migrate, restore_release

from .arrivals import consultation_args as consultation_args

pytestmark = pytest.mark.django_db(transaction=True)
PRIOR = ("consultations", "0001_initial")


def earlier_insert(original):
    """An earlier writer would insert a normal order and its usual parts."""
    case = Case.objects.get(pk=original.pk)
    part = case.parts.order_by("sequence").first()
    case.pk = None
    case.submission_id = uuid4()
    case.year, case.sequence, case.number = take_number(case.case_type.prefix, timezone.now())
    Case.objects.bulk_create([case])
    part.pk = None
    part.case_id = case.pk
    Part.objects.bulk_create([part])
    return case


def test_open_and_signed_cases_keep_their_history(
    accessioner, supervisor, surgical, drafted, signer, synthetic_pdf, consultation_args
):
    # Issue the unmarked case while the current reader has its material rules.
    # Only the historical writer below runs on the pre-activation schema.
    changed = CASE_TYPE.change(supervisor, surgical, kind=CaseKind.CONSULTATION)
    issued = sign(signer, drafted)
    frozen = bytes(ReportFile.objects.with_pdf().get(pk=issued.pk).pdf)
    with restore_release():
        migrate(PRIOR)
        with before_remote_sites():
            with transaction.atomic():
                earlier = earlier_insert(drafted)
            saved = archive(
                CaseType,
                CaseNumberCounter,
                Case,
                Part,
                ReportVersion,
                ReportFile,
                SignOff,
                AuditEvent,
            )
            assert bytes(ReportFile.objects.with_pdf().get(pk=issued.pk).pdf) == frozen
            assert not Consultation.objects.exists()
    assert archive(*saved) == saved
    assert not is_consultation(accessioner, earlier.pk)
    assert not is_consultation(accessioner, drafted.pk)
    assert bytes(ReportFile.objects.with_pdf().get(pk=issued.pk).pdf) == frozen
    with pytest.raises(IntegrityError, match="Record the source"), transaction.atomic():
        earlier_insert(drafted)
    assert archive(*saved) == saved
    current = receive(actor=accessioner, **consultation_args(case_type=changed))
    assert current.sequence == earlier.sequence + 1 and is_consultation(accessioner, current.pk)
    assert ReceiptLine.objects.get().consultation_id == current.pk
    with pytest.raises(ValidationError) as refused:
        CASE_TYPE.change(supervisor, changed, kind=CaseKind.SURGICAL)
    assert refused.value.message_dict == {"kind": [SIGNED_KIND_FIXED]}
    with pytest.raises(IntegrityError, match="signed report"), transaction.atomic():
        CaseType.objects.filter(pk=changed.pk).update(kind=CaseKind.SURGICAL)
    # A later material guard runs first on a real rollback. Exercise activation's
    # own refusal independently as well, so neither can mask a missing guard.
    activation = import_module("consultations.migrations.0002_intake_rules")
    with (
        pytest.raises(DatabaseError, match="Refusing to unapply consultations.0002"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(activation.REVERSE)
    with restore_release(), pytest.raises(DatabaseError, match="Refusing to remove material rules"):
        migrate(PRIOR)
    assert is_consultation(accessioner, current.pk)
    assert not is_consultation(accessioner, earlier.pk)
    assert bytes(ReportFile.objects.with_pdf().get(pk=issued.pk).pdf) == frozen
