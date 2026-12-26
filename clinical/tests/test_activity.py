"""The access review follows a test order to its case and to the case's patient at each change.
Synthetic data only."""

import pytest
from django.contrib.auth.models import Permission

from access_review.tests.test_merges import entries, event_key
from accounts.roles import REVIEW_ACCESS_CAPABILITY
from clinical.tests.test_orders import cancel, place
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient

pytestmark = pytest.mark.django_db


def test_an_order_and_its_cancellation_name_the_case_and_its_patient_then(
    make_user, accessioner, supervisor, case, specimen, glucose, other_patient
):
    reader = make_user("activity-reviewer", "billing")
    reader.user_permissions.add(
        Permission.objects.get(
            codename=REVIEW_ACCESS_CAPABILITY, content_type__app_label="accounts"
        )
    )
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
