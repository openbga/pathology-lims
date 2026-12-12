"""Cross-record guarantees at the database boundary, including direct report writes."""

from importlib import import_module

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from reports.tests.test_database import at_commit, insert_file, insert_version
from requisitions.models import Decision, Deficiency, OralRequest, RejectedPart
from signout.diagnosis import save_diagnosis
from signout.models import DiagnosisPart

from .helpers import decided, raised

pytestmark = pytest.mark.django_db


def test_even_a_direct_version_waits_for_every_hold_but_not_admin(
    case, parts, signer, reason, accessioner
):
    first = raised(accessioner, case, reason, parts[0])
    second = raised(accessioner, case, reason)
    raised(accessioner, case, reason, holding=False)
    for issue in (first, second):
        with pytest.raises(DatabaseError, match="requisition hold"), transaction.atomic():
            insert_version(case, signer)
        decided(accessioner, issue)
    version, _ = insert_version(case, signer)
    insert_file(version)
    at_commit()
    with pytest.raises(DatabaseError, match="open case"), transaction.atomic():
        OralRequest.objects.create(case=case, requested_at=timezone.now(), recorded_by=accessioner)
    with pytest.raises(DatabaseError, match="open case"), transaction.atomic():
        Deficiency.objects.create(
            case=case,
            reason=reason,
            reason_revision=reason.revision,
            reason_name=reason.name,
            note="Late issue",
            holding=True,
            specimen_failure=False,
            raised_by=accessioner,
        )


@pytest.mark.parametrize("name", ["0001_initial", "0002_history", "0003_report_guard"])
def test_intake_history_refuses_migration_reversal(name, case, reason, accessioner):
    raised(accessioner, case, reason)
    guard = import_module(f"requisitions.migrations.{name}").REVERSE_GUARD
    with pytest.raises(DatabaseError, match="Refusing to unapply"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(guard)
    assert Deficiency.objects.exists()


def test_active_diagnosis_and_rejection_are_exclusive_in_both_directions(
    assigned, parts, signer, accessioner, reason
):
    draft = save_diagnosis(
        actor=signer, case_id=assigned.pk, parts=[parts[0].pk], text="Synthetic report."
    )
    covered = raised(accessioner, assigned, reason, parts[0])
    with pytest.raises(DatabaseError, match="active diagnosis"), transaction.atomic():
        decision = Decision.objects.create(
            deficiency=covered,
            outcome="reject",
            parts=["A"],
            reviewed_material=True,
            note="Reviewed",
            condition="Synthetic",
            disposition="Returned",
            decided_by=accessioner,
        )
        RejectedPart.objects.create(part=parts[0], decision=decision)
    other = raised(accessioner, assigned, reason, parts[1])
    decided(accessioner, other, "reject", reviewed_material=True)
    with pytest.raises(DatabaseError, match="rejected part"), transaction.atomic():
        DiagnosisPart.objects.create(
            diagnosis=draft, part=parts[1], linked_in=1, linked_at=draft.created_at
        )
    assert DiagnosisPart.objects.get().part_id == parts[0].pk
    assert RejectedPart.objects.get().part_id == parts[1].pk
