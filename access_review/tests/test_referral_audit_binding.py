"""A later copy cannot supply missing facts for a handover or send-out change."""

import pytest
from django.db import transaction

from core.audit import record_event
from custody import events
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from referrals import dispatch, returns
from referrals.tests.test_dispatch import immediate, scanning, sending
from referrals.tests.test_dispatch import inside as inside
from referrals.tests.test_dispatch import outside as outside
from stations.tests.conftest import *  # noqa: F403 - the direct slide

from .test_merges import entries

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("same_write", [False, True], ids=["later-transaction", "same-transaction"])
def test_later_complete_copy_cannot_replace_an_incomplete_original(
    reader,
    supervisor,
    case,
    material,
    outside,
    inside,
    patient,
    other_patient,
    monkeypatch,
    same_write,
):
    exact = []
    kept = set()
    later = set()

    def incomplete(**values):
        event = record_event(**(values | {"after": {"case": case.pk}}))
        kept.add(("change", str(event.pk)))
        if same_write:
            # A restore in one transaction gives both rows the same transaction ID.
            later.add(("change", str(record_event(**values).pk)))
        else:
            exact.append(values)

    with monkeypatch.context() as patch:
        for module in (dispatch, returns, events):
            patch.setattr(module, "record_event", incomplete)
        sent = dispatch.send(**sending(supervisor, case, outside, material.direct))
        returns.scan(**scanning(supervisor, sent, inside))
    # The original trigger checks the actor, action, target and transaction only.
    immediate()
    assert len(kept) == 4
    move(supervisor, case.pk, other_patient)
    if not same_write:
        with transaction.atomic():
            later = {("change", str(record_event(**values).pk)) for values in exact}
    assert len(later) == 4
    for person in (patient, other_patient):
        assert (kept | later).isdisjoint(entries(reader, patient=person.pk))
    rows = entries(reader, source="change")
    for key in kept | later:
        assert rows[key]["patient"] is None and rows[key]["case_id"] is None


def test_a_sole_exact_audit_can_still_bind_after_transaction_ids_change(
    reader,
    supervisor,
    case,
    material,
    outside,
    patient,
    monkeypatch,
):
    # A savepoint gives the rows distinct transaction IDs like a logical restore.
    # Exercise the projection inside the transaction, then discard this synthetic state.
    def distinct_transaction(**values):
        with transaction.atomic():
            return record_event(**values)

    with transaction.atomic():
        monkeypatch.setattr(dispatch, "record_event", distinct_transaction)
        dispatch.send(**sending(supervisor, case, outside, material.direct))
        (row,) = entries(
            reader, patient=patient.pk, record_type="referrals.dispatchrevision"
        ).values()
        assert row["case_id"] == case.pk and row["patient"]["pk"] == patient.pk
        transaction.set_rollback(True)
