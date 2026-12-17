"""D16 (round-two verification): a draft's immutable creation record and its first revision name
the same author and time. Adopted from the reviewer's test_review_diagnosis_verify_neighbours.py;
the link now names the change that made it (linked_in, migration 0005), the refusal is matched to
its rule, and the same transaction with an agreeing origin commits. Synthetic data only."""

from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from signout.models import Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.tests.diagnosis_helpers import *  # noqa: F403 - synthetic case and part fixtures

pytestmark = pytest.mark.django_db(transaction=True)


def first_save(mine, pathologist, ids, now, **origin):
    row = Diagnosis.objects.create(
        case=mine,
        text="Initial synthetic draft.",
        updated_by=pathologist,
        updated_at=now,
        **origin,
    )
    DiagnosisPart.objects.create(diagnosis=row, part_id=ids[0], linked_in=1, linked_at=now)
    DiagnosisRevision.objects.create(
        diagnosis=row, number=1, text=row.text, parts="A", saved_by=pathologist, saved_at=now
    )
    return row


@pytest.mark.parametrize("field", ["created_by", "created_at"])
def test_immutable_origin_agrees_with_the_first_save(
    field, mine, pathologist, pathologist_two, ids
):
    now = timezone.now()
    origin = {"created_by": pathologist, "created_at": now}
    origin[field] = pathologist_two if field == "created_by" else now + timedelta(days=1)
    with (
        pytest.raises(IntegrityError, match="diagnosis_created_by_its_first_save"),
        transaction.atomic(),
    ):
        first_save(mine, pathologist, ids, now, **origin)
    assert not Diagnosis.objects.filter(case=mine).exists()


def test_an_origin_that_is_the_first_save_commits(mine, pathologist, ids):
    now = timezone.now()
    with transaction.atomic():
        row = first_save(mine, pathologist, ids, now, created_by=pathologist, created_at=now)
    first = row.revisions.get()
    assert (row.created_by_id, row.created_at) == (first.saved_by_id, first.saved_at)
