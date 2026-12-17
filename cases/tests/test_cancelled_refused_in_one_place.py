""" "Cancelled" is refused in one place every shared writer passes (review CC-15): the attachment
writer's registered policy for a case refuses a cancelled one, read under the case's lock, so a
file cannot be added to a cancelled case by any path. The independent review's check is adopted.
Synthetic data only."""

# The page tests' fixture `case` is imported by name.
# ruff: noqa: F811

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction

from attachments.inspection import inspect_bytes
from attachments.models import Attachment
from attachments.owners import kind_of
from attachments.services import attach
from cases.tests.test_correction_services import cancel

from .test_correction_pages import case  # noqa: F401

pytestmark = pytest.mark.django_db


def test_attachment_owner_tracks_current_case_state(accessioner, case):
    attachment_kind = kind_of("cases.case")
    assert attachment_kind.attachable(accessioner, case)
    cancel(accessioner, case)
    case.refresh_from_db()
    assert not attachment_kind.attachable(accessioner, case)


def test_the_shared_writer_refuses_a_cancelled_case(accessioner, case):
    stale = type(case).objects.get(pk=case.pk)  # read before the cancellation
    cancel(accessioner, case)
    # The one refusal of a closed case (cases.services.refuse_closed), naming its stage (sign-out's
    # fit with this item: code "closed" and the stage, where this said "not attachable").
    with pytest.raises(ValidationError) as refused, transaction.atomic():
        attach(actor=accessioner, owner=stale, files=[inspect_bytes("scan.txt", b"synthetic")])
    assert refused.value.code == "closed" and refused.value.params == {"stage": "cancelled"}
    assert "Cancelled" in refused.value.messages[0]
    assert not Attachment.objects.filter(owner_id=str(case.pk)).exists()


def test_a_case_in_work_still_takes_files(accessioner, case):
    with transaction.atomic():
        added = attach(
            actor=accessioner, owner=case, files=[inspect_bytes("scan.txt", b"synthetic")]
        )
    assert len(added) == 1


def test_only_an_accessioner_adds_files(billing, case):
    assert not kind_of("cases.case").attachable(billing, case)
