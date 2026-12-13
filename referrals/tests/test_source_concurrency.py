"""The waiting actor must decide from committed evidence in a fresh statement."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.urls import reverse

from accounts.acting import close_access, holding
from attachments.models import Attachment, AttachmentBlob
from core.models import AccessKind, AccessRecord
from custody.tests.helpers import edit
from emergency.tests.test_case_moves_and_cancellations import move as move_patient
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from labels.tests.test_concurrency import waiting
from referrals import dispatch, sources
from referrals import dispatch_selectors as requests
from referrals import source_selectors as read
from referrals.models import Source, SourceWithdrawal
from reports.tests.conftest import sign
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, decision, sending
from .test_dispatch import outside as outside
from .test_sources import SECOND, action, intake
from .test_sources import sent as sent

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("terminal", [dispatch.cancel, dispatch.void])
@pytest.mark.parametrize("intake_first", [False, True])
def test_only_the_first_receipt_or_reporting_decision_stands(
    sent, supervisor, viewer_accessioner, terminal, intake_first
):
    receipt = (sources.upload, intake(viewer_accessioner, sent))
    ending = (terminal, decision(supervisor, sent, terminal.__name__))
    (winner, first), (other, last) = (receipt, ending) if intake_first else (ending, receipt)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            winner(**first)
            pending = waiting(pool, other, **last)
        with pytest.raises(ValidationError):
            pending.result(timeout=20)
    assert Source.objects.exists() == Attachment.objects.exists() == intake_first
    assert requests.reportable().exists() == intake_first


@pytest.mark.parametrize("race", ["retry", "same token", "second", "rollback"])
def test_one_committed_upload_and_exact_retry(sent, supervisor, viewer_accessioner, race):
    first = intake(viewer_accessioner, sent)
    other = intake(supervisor, sent, SECOND)
    if race in ("retry", "same token"):
        other = first | {"report_number": "Different"} if race == "same token" else first
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            source = sources.upload(**first)
            pending = waiting(pool, sources.upload, **other)
            if race == "rollback":
                transaction.set_rollback(True)
        if race == "retry":
            assert pending.result(timeout=20) == source
        elif race == "rollback":
            assert pending.result(timeout=20).pk != source.pk
        else:
            with pytest.raises(ValidationError):
                pending.result(timeout=20)
    assert Source.objects.get().sequence == 1
    assert Attachment.objects.count() == AttachmentBlob.objects.count() == 1
    assert Source.objects.get().actor == (supervisor if race == "rollback" else viewer_accessioner)


@pytest.mark.parametrize("change", ["actor", "patient", "location", "dispatch"])
def test_intake_rechecks_after_wait(
    sent,
    supervisor,
    viewer_accessioner,
    outside,
    other_patient,
    change,
):
    fields = intake(viewer_accessioner, sent)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if change == "actor":
                close_access([viewer_accessioner.pk])
                viewer_accessioner.user_permissions.clear()
            elif change == "patient":
                move_patient(supervisor, sent.case_id, other_patient)
            elif change == "location":
                edit(supervisor, outside.location_revision.location, name="New example location")
            else:
                dispatch.correct(**correction(supervisor, sent, test="New request details"))
            pending = waiting(pool, sources.upload, **fields)
        with pytest.raises(PermissionDenied if change == "actor" else ValidationError):
            pending.result(timeout=20)
    assert not Source.objects.exists() and not Attachment.objects.exists()


@pytest.mark.parametrize("replacement_first", [False, True])
def test_withdrawal_and_replacement_need_the_same_review(
    sent,
    supervisor,
    viewer_accessioner,
    replacement_first,
):
    sources.upload(**intake(supervisor, sent))
    correction = (sources.upload, intake(viewer_accessioner, sent, SECOND))
    withdrawal = (sources.withdraw, action(supervisor, sent))
    (winner, first), (other, last) = (
        (correction, withdrawal) if replacement_first else (withdrawal, correction)
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            winner(**first)
            pending = waiting(pool, other, **last)
        with pytest.raises(ValidationError):
            pending.result(timeout=20)
    assert SourceWithdrawal.objects.exists() != replacement_first
    assert Source.objects.count() == (2 if replacement_first else 1)


def test_download_rechecks_withdrawal_before_reading(sent, supervisor, viewer_accessioner, client):
    sources.upload(**intake(supervisor, sent))
    client.force_login(viewer_accessioner)
    url = reverse("attachments:download", args=[Attachment.objects.get().pk])
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            sources.withdraw(**action(supervisor, sent))
            pending = waiting(pool, client.get, url)
        assert pending.result(timeout=20).status_code == 403
    assert not AccessRecord.objects.filter(kind=AccessKind.FILE).exists()


def _for_release(user, case_id, source_id):
    with transaction.atomic(), holding(user) as current:
        return read.for_release(current, case_id, source_id, lock=True)


@pytest.mark.parametrize("withdraw", [True, False])
@pytest.mark.usefixtures("renderer")
def test_signing_decision_waits_for_the_active_file(
    slide_case,
    supervisor,
    signer,
    viewer_signer,
    outside,
    withdraw,
):
    case, slide = slide_case
    sent = dispatch.send(**sending(supervisor, case, outside, slide))
    source = sources.upload(**intake(supervisor, sent))
    sign(signer, case)
    assert _for_release(viewer_signer, case.pk, source.pk)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            if withdraw:
                sources.withdraw(**action(supervisor, sent))
            else:
                sources.upload(**intake(supervisor, sent, SECOND))
            pending = waiting(pool, _for_release, viewer_signer, case.pk, source.pk)
        assert pending.result(timeout=20) is None


def test_no_snapshot_writes(sent, supervisor):
    fields = intake(supervisor, sent)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with pytest.raises(ValidationError, match="READ COMMITTED"):
            sources.upload(**fields)
    assert not Source.objects.exists()
