"""Commit order decides whether a submitted contact still matches the page."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction

from clients.services import update_contact
from reports import contacts
from reports.models import AmendmentContact
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.test_amendment_contacts import REASON, events, recording, voiding
from reports.tests.test_amendment_contacts import issued as issued
from reports.tests.test_amendment_contacts import recipient as recipient
from reports.tests.test_review_round1_handoffs import WAIT, backend_pid, submit, wait_for_block

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("synthetic_pdf")]


def test_racing_new_entries_then_a_correction_and_void_each_keep_one_winner(
    issued, accessioner, supervisor, recipient
):
    _, version = issued
    initial = recording(accessioner, version, recipient)
    another = recording(supervisor, version, recipient)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first = contacts.record_contact(**initial)
            pid, waiting = submit(pool, lambda: contacts.record_contact(**another))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError, match="out of date"):
            waiting.result(timeout=WAIT)

        correction = recording(supervisor, version, recipient, prior=first, method="fax")
        void = voiding(accessioner, version, first)
        with transaction.atomic():
            final = contacts.record_contact(**correction)
            pid, waiting = submit(pool, lambda: contacts.void_contact(**void))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(ValidationError, match="out of date"):
            waiting.result(timeout=WAIT)
    assert list(AmendmentContact.objects.all()) == [first, final]
    assert list(events().values_list("action", flat=True)) == [
        contacts.RECORDED,
        contacts.CORRECTED,
    ]


@pytest.mark.parametrize("change", ["recipient", "sender", "recorder"])
def test_contact_waits_for_directory_and_role_changes_before_rechecking(
    change, issued, recipient, accessioner, supervisor, signer
):
    _, version = issued
    request = recording(accessioner, version, recipient, sender_id=signer.pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "recipient":
                update_contact(
                    actor=supervisor,
                    contact_id=recipient.pk,
                    expected_revision=recipient.revision,
                    reason=REASON,
                    is_active=False,
                )
            elif change == "sender":
                signer.groups.clear()
            else:
                accessioner.groups.clear()
            pid, waiting = submit(pool, lambda: contacts.record_contact(**request))
            wait_for_block(pid, backend_pid(), waiting)
        with pytest.raises(PermissionDenied if change == "recorder" else ValidationError):
            waiting.result(timeout=WAIT)
    assert not AmendmentContact.objects.exists() and not events().exists()


def test_contact_refuses_an_older_snapshot(issued, recipient, accessioner):
    _, version = issued
    request = recording(accessioner, version, recipient)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            contacts.record_contact(**request)
    assert not AmendmentContact.objects.exists() and not events().exists()
