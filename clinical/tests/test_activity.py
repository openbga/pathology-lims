"""The access review follows a test order to its case and to the case's patient at each change.
Synthetic data only."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import Permission

from access_review.tests.test_merges import entries, event_key
from accounts.roles import REVIEW_ACCESS_CAPABILITY
from clinical.tests.test_orders import WHY, cancel, place
from clinical.tests.test_results import SECRET, record
from clinical.tests.test_returns import confirm, send_back
from clinical.tests.test_reviews import mark
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient

pytestmark = pytest.mark.django_db


def access_reviewer(make_user):
    reader = make_user("activity-reviewer", "billing")
    reader.user_permissions.add(
        Permission.objects.get(
            codename=REVIEW_ACCESS_CAPABILITY, content_type__app_label="accounts"
        )
    )
    return reader


def test_an_order_and_its_cancellation_name_the_case_and_its_patient_then(
    make_user, accessioner, supervisor, case, specimen, glucose, other_patient
):
    reader = access_reviewer(make_user)
    first = case.patient_id
    (order,) = place(accessioner, specimen, glucose)
    move(supervisor, case.pk, other_patient)
    cancel(accessioner, order)
    placed = event_key("clinical_order.placed", order)
    cancelled = event_key("clinical_order.cancelled", order)
    before = entries(reader, patient=first, source="change")
    after = entries(reader, patient=other_patient.pk, source="change")
    assert before.keys() & {placed, cancelled} == {placed}
    assert after.keys() & {placed, cancelled} == {cancelled}
    assert before[placed]["case_number"] == after[cancelled]["case_number"] == case.number


def test_a_result_and_its_correction_name_the_case_and_its_patient_then(
    make_user, accessioner, recorder, reviewer, supervisor, case, specimen, count, other_patient
):
    reader = access_reviewer(make_user)
    first = case.patient_id
    (order,) = place(accessioner, specimen, count)
    one = record(recorder, order, Decimal(1), "None", SECRET)
    move(supervisor, case.pk, other_patient)
    two = record(recorder, order, Decimal(2), "None", SECRET, expected=1, why=WHY)
    mark(reviewer, order, 2)
    recorded = event_key("clinical_result.recorded", one)
    corrected = event_key("clinical_result.corrected", two)
    reviewed = event_key("clinical_result.reviewed", two)
    before = entries(reader, patient=first, source="change")
    after = entries(reader, patient=other_patient.pk, source="change")
    assert before.keys() & {recorded, corrected, reviewed} == {recorded}
    assert after.keys() & {recorded, corrected, reviewed} == {corrected, reviewed}
    assert before[recorded]["case_number"] == after[corrected]["case_number"] == case.number
    assert after[reviewed]["case_number"] == case.number
    assert SECRET not in str(before[recorded]) + str(after[corrected]) + str(after[reviewed])


def test_a_return_and_its_confirmation_name_the_case_and_its_patient_then(
    make_user, accessioner, recorder, reviewer, supervisor, case, specimen, count, other_patient
):
    reader = access_reviewer(make_user)
    first = case.patient_id
    (order,) = place(accessioner, specimen, count)
    result = record(recorder, order, Decimal(1), "None", SECRET)
    send_back(reviewer, order)
    move(supervisor, case.pk, other_patient)
    confirm(recorder, order)
    returned = event_key("clinical_result.returned", result)
    confirmed = event_key("clinical_result.confirmed", result)
    before = entries(reader, patient=first, source="change")
    after = entries(reader, patient=other_patient.pk, source="change")
    assert before.keys() & {returned, confirmed} == {returned}
    assert after.keys() & {returned, confirmed} == {confirmed}
    assert before[returned]["case_number"] == after[confirmed]["case_number"] == case.number
    assert SECRET not in str(before[returned]) + str(after[confirmed])
