"""Correcting a case's dates checks its existing parts under the case's lock (review CC-04): a
collection day after a part's removal, or a receipt before it, is refused, as accessioning and a
part's correction would refuse it; dates the parts still fit are saved. The independent review's
reproduction is adopted. Synthetic data only."""

from datetime import date, datetime, time, timedelta

import pytest
from django.core.exceptions import ValidationError

from cases.days import laboratory_zone
from cases.models import Case, CaseCorrection
from cases.services import accession_case
from cases.tests import issued
from core.models import AuditEvent

pytestmark = pytest.mark.django_db

REASON = "The laboratory reviewed the synthetic requisition."
COLLECTION = date(2025, 2, 4)


def at(day, hour):
    return datetime.combine(day, time(hour), tzinfo=laboratory_zone())


@pytest.fixture
def review_case(accession_args, accessioner):
    # The removal is a day before receipt, allowing checks at either boundary.
    args = accession_args(
        collected_on=COLLECTION, received_at=at(COLLECTION + timedelta(days=1), 15)
    )
    args["parts"][0].update(removed_at=at(COLLECTION, 12))
    return Case.objects.get(pk=accession_case(actor=accessioner, **args).pk)


def edit_case(record, actor, **changes):
    from cases.tests.test_corrections_concurrency import details_of

    return issued.correct_case(
        actor=actor,
        case_id=record.pk,
        expected_revision=record.revision,
        expected_patient=record.patient_id,
        reason=REASON,
        **details_of(record, **changes),
    )


@pytest.mark.parametrize("changed", ["collected_on", "received_at"])
def test_corrected_case_dates_remain_consistent_with_existing_part_removal(
    accessioner, review_case, changed
):
    revision = review_case.revision
    original = getattr(review_case, changed)
    value = COLLECTION + timedelta(days=1) if changed == "collected_on" else at(COLLECTION, 11)
    with pytest.raises(ValidationError) as refused:
        edit_case(review_case, accessioner, **{changed: value})
    assert changed in refused.value.message_dict
    assert "Part A" in refused.value.message_dict[changed][0]
    review_case.refresh_from_db()
    assert getattr(review_case, changed) == original and review_case.revision == revision
    assert not CaseCorrection.objects.filter(case=review_case).exists()
    assert not AuditEvent.objects.filter(
        action="case.corrected", object_id=str(review_case.pk)
    ).exists()


def test_dates_the_parts_still_fit_are_saved(accessioner, review_case):
    record = edit_case(review_case, accessioner, received_at=at(COLLECTION + timedelta(days=1), 16))
    assert record.fields == ["received_at"]


def test_inconsistent_receipt_is_identified_when_both_case_dates_are_edited(
    review_case, accessioner
):
    """The review's reproduction (CC-26), adopted: the collection day a day earlier, the receipt
    an hour before the part's removal; only the receipt conflicts."""
    with pytest.raises(ValidationError) as refused:
        edit_case(
            review_case,
            accessioner,
            collected_on=COLLECTION - timedelta(days=1),
            received_at=at(COLLECTION, 11),
        )
    assert not CaseCorrection.objects.filter(case=review_case).exists()
    assert set(refused.value.message_dict) == {"received_at"}


def test_a_collection_day_after_the_removal_is_named_when_both_dates_are_edited(
    review_case, accessioner
):
    with pytest.raises(ValidationError) as refused:
        edit_case(
            review_case,
            accessioner,
            collected_on=COLLECTION + timedelta(days=1),
            received_at=at(COLLECTION + timedelta(days=1), 16),
        )
    assert set(refused.value.message_dict) == {"collected_on"}
    assert not CaseCorrection.objects.filter(case=review_case).exists()
