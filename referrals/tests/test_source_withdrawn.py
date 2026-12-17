"""A signer may bind a correction to a withdrawal without obtaining a withdrawn PDF."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.acting import holding
from accounts.models import CapabilityEnd
from accounts.roles import PATIENT_CAPABILITY, SIGN_OUT_CAPABILITY
from attachments.models import Attachment
from cases.tests import issued
from cases.tests.test_patient_merge_history import merge
from core.models import AccessKind, AccessRecord
from emergency.tests.conftest import grant_emergency as grant_emergency
from emergency.tests.conftest import make_use as make_use
from emergency.tests.test_case_moves_and_cancellations import move
from emergency.tests.test_case_moves_and_cancellations import other_patient as other_patient
from labels.tests.test_concurrency import waiting
from referrals import dispatch, returns, sources
from referrals import source_selectors as read
from reports.tests.conftest import sign
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import correction, immediate, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside
from .test_sources import NUMBER, SECOND, action, intake, ready, reveal_request
from .test_sources import sent as sent

pytestmark = pytest.mark.django_db


@pytest.fixture
def signed_send(renderer, slide_case, outside, supervisor, signer):
    case, slide = slide_case
    sent = dispatch.send(**sending(supervisor, case, outside, slide))
    sign(signer, case)
    return sent


def withdrawn(source_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT referrals_source_withdrawn(%s)", [source_id])
        return cursor.fetchone()[0]


def locked(user, case_id, source_id):
    with transaction.atomic(), holding(user) as current:
        return read.for_withdrawal(current, case_id, source_id, lock=True)


def test_only_an_exact_current_withdrawal_gives_private_correction_evidence(
    signed_send, supervisor, viewer_signer, client, outside, another_case
):
    sent = signed_send
    source = sources.upload(**intake(supervisor, sent))
    assert ready(source) and not withdrawn(source.pk)
    assert read.for_withdrawal(viewer_signer, sent.case_id, source.pk) is None
    receipt = read.for_release(viewer_signer, sent.case_id, source.pk)
    reason = "Private synthetic explanation."
    decision = sources.withdraw(**(action(supervisor, sent) | {"reason": reason}))
    immediate()
    assert withdrawn(source.pk) and not ready(source)
    assert read.for_release(viewer_signer, sent.case_id, source.pk) is None
    assert read.for_withdrawal(viewer_signer, another_case.pk, source.pk) is None
    assert read.for_withdrawal(viewer_signer, sent.case_id, source.pk + 1000) is None
    assert read.for_withdrawal(viewer_signer, sent.case_id, False) is None
    assert not withdrawn(source.pk + 1000)
    with CaptureQueriesContext(connection) as captured:
        evidence = read.for_withdrawal(viewer_signer, sent.case_id, source.pk)
    assert evidence == locked(viewer_signer, sent.case_id, source.pk)
    assert evidence.pk == source.pk and evidence.binding != receipt.binding
    assert evidence.attachment_id is None and receipt.attachment_id
    assert evidence.locations[0].address == outside.address and evidence.test == receipt.test
    private = ("report_number", "attachmentblob", "original_name", "withdrawal_reason", '"reason"')
    assert [field for field in private if field in str(list(captured))] == []
    file = Attachment.objects.get()
    assert not any(
        value in repr(evidence)
        for value in (NUMBER.strip(), reason, file.sha256, file.original_name)
    )
    client.force_login(viewer_signer)
    assert client.get(reverse("attachments:download", args=[file.pk])).status_code == 403
    with pytest.raises(PermissionDenied):
        read.reveal_number(reveal_request(viewer_signer), sent.case_id, sent.pk, source.pk)
    assert not AccessRecord.objects.filter(kind__in=(AccessKind.REVEALED, AccessKind.FILE)).exists()
    revised = dispatch.correct(**correction(supervisor, sent, test="Revised test name"))
    changed = read.for_withdrawal(viewer_signer, sent.case_id, source.pk)
    assert changed.dispatch_revision_id == revised.pk != decision.dispatch_revision_id
    assert changed.test == revised.test and changed.binding != evidence.binding
    assert changed.locations == evidence.locations and changed.attachment_id is None
    assert changed == locked(viewer_signer, sent.case_id, source.pk)
    immediate()


def test_restoring_or_replacing_the_original_ends_the_withdrawal_path(
    signed_send, supervisor, viewer_signer
):
    sent = signed_send
    first = sources.upload(**intake(supervisor, sent))
    sources.withdraw(**action(supervisor, sent))
    assert withdrawn(first.pk)
    assert read.for_withdrawal(viewer_signer, sent.case_id, first.pk)

    restored = sources.upload(**intake(supervisor, sent))
    assert ready(restored) and not withdrawn(restored.pk) and not withdrawn(first.pk)
    for source in (first, restored):
        assert locked(viewer_signer, sent.case_id, source.pk) is None

    current = sources.upload(**intake(supervisor, sent, SECOND))
    sources.withdraw(**action(supervisor, sent, index=1))
    assert not withdrawn(restored.pk) and ready(current)
    sources.withdraw(**action(supervisor, sent))
    assert withdrawn(current.pk)
    for old in (first, restored):
        assert not withdrawn(old.pk) and not ready(old)
        with CaptureQueriesContext(connection) as queries:
            assert read.for_withdrawal(viewer_signer, sent.case_id, old.pk) is None
        assert "sha256" not in str(list(queries))
    file = Attachment.objects.get(owner_id=str(current.pk))
    with CaptureQueriesContext(connection) as queries:
        evidence = read.for_withdrawal(viewer_signer, sent.case_id, current.pk)
    assert evidence.attachment_id is None
    (digest_query,) = [q["sql"] for q in queries if "sha256" in q["sql"]]
    assert f'WHERE "attachments_attachment"."id" = {file.pk} ' in digest_query
    immediate()


@pytest.mark.parametrize("loss", [PATIENT_CAPABILITY, SIGN_OUT_CAPABILITY, "role", "expired"])
def test_lost_role_or_capability_invalidates_a_signers_review(
    signed_send, supervisor, viewer_signer, loss
):
    sent = signed_send
    source = sources.upload(**intake(supervisor, sent))
    sources.withdraw(**action(supervisor, sent))
    assert read.for_withdrawal(viewer_signer, sent.case_id, source.pk)
    if loss == "role":
        viewer_signer.groups.clear()
    elif loss == "expired":
        CapabilityEnd.objects.create(
            user=viewer_signer,
            permission=viewer_signer.user_permissions.get(codename=PATIENT_CAPABILITY),
            ends_at=timezone.now() - timedelta(days=1),
        )
    else:
        viewer_signer.user_permissions.remove(viewer_signer.user_permissions.get(codename=loss))
    for operation in (read.for_withdrawal, locked):
        with pytest.raises(PermissionDenied):
            operation(viewer_signer, sent.case_id, source.pk)


def test_emergency_use_portal_and_withdrawal_authority_never_grant_signing_access(
    signed_send, supervisor, signer, make_user, clinic, grant_emergency, make_use
):
    from emergency.access import use_in_force

    sent = signed_send
    source = sources.upload(**intake(supervisor, sent))
    sources.withdraw(**action(supervisor, sent))
    grant_emergency(signer)
    use = make_use(signer, sent.case)
    assert use_in_force(signer, sent.case_id).pk == use.pk
    for user in (signer, supervisor, make_user("withdrawal-portal", client=clinic)):
        with pytest.raises(PermissionDenied):
            read.for_withdrawal(user, sent.case_id, source.pk)


def test_an_unsigned_case_has_no_correction_and_cancellation_ends_eligibility(
    sent, supervisor, viewer_signer, inside
):
    source = sources.upload(**intake(supervisor, sent))
    sources.withdraw(**action(supervisor, sent))
    assert withdrawn(source.pk) and not ready(source)
    assert read.for_withdrawal(viewer_signer, sent.case_id, source.pk) is None
    returns.scan(**scanning(supervisor, sent, inside))
    issued.cancel_case(actor=supervisor, case_id=sent.case_id, reason="Synthetic duplicate.")
    assert not withdrawn(source.pk)
    assert read.for_withdrawal(viewer_signer, sent.case_id, source.pk) is None
    assert read.history(supervisor, sent.case_id, sent.pk).rows[0].withdrawn_at
    immediate()


@pytest.mark.usefixtures("renderer")
@pytest.mark.parametrize("review", ["absent", "current", "stale"])
def test_withdrawal_needs_the_latest_move_even_after_a_move_back(
    slide_case, outside, supervisor, signer, viewer_signer, other_patient, review
):
    case, slide = slide_case
    sent = dispatch.send(**sending(supervisor, case, outside, slide))
    source = sources.upload(**intake(supervisor, sent))
    original = case.patient
    move(supervisor, case.pk, other_patient)
    if review != "absent":
        sources.review(**action(supervisor, sent, "review"))
    if review == "stale":
        move(supervisor, case.pk, original)
    sources.withdraw(**action(supervisor, sent))
    assert withdrawn(source.pk) == (review == "current")
    sign(signer, case)
    evidence = read.for_withdrawal(viewer_signer, case.pk, source.pk)
    assert bool(evidence) == (review == "current")
    assert evidence == locked(viewer_signer, case.pk, source.pk)
    immediate()


def test_a_closed_case_keeps_its_recorded_patient_after_a_merge(
    signed_send, supervisor, viewer_signer, other_patient
):
    sent = signed_send
    source = sources.upload(**intake(supervisor, sent))
    sources.withdraw(**action(supervisor, sent))
    assert withdrawn(source.pk)
    merge(supervisor, other_patient, sent.case.patient)
    sent.case.refresh_from_db()
    assert sent.case.patient_id == source.patient_id
    assert withdrawn(source.pk) and not ready(source)
    assert locked(viewer_signer, sent.case_id, source.pk).attachment_id is None
    immediate()


@pytest.mark.django_db(transaction=True)
def test_locked_review_rechecks_a_waited_for_withdrawal_or_restoration(
    signed_send, supervisor, viewer_signer
):
    sent = signed_send
    source = sources.upload(**intake(supervisor, sent))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            sources.withdraw(**action(supervisor, sent))
            decision = waiting(pool, locked, viewer_signer, sent.case_id, source.pk)
        assert decision.result(timeout=20).attachment_id is None
        with transaction.atomic():
            restored = sources.upload(**intake(supervisor, sent))
            decision = waiting(pool, locked, viewer_signer, sent.case_id, source.pk)
        assert decision.result(timeout=20) is None
    assert ready(restored) and not withdrawn(source.pk)


@pytest.mark.parametrize("damaged", [b"short", SECOND])
def test_verified_bytes_remain_necessary_for_a_withdrawal(
    signed_send, supervisor, viewer_signer, damaged
):
    sent = signed_send
    source = sources.upload(**intake(supervisor, sent))
    sources.withdraw(**action(supervisor, sent))
    file = Attachment.objects.get()
    immediate()
    # Simulate storage damage on this transaction's synthetic copy only.
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE attachments_attachmentblob DISABLE TRIGGER USER")
        cursor.execute(
            "UPDATE attachments_attachmentblob SET data = %s WHERE attachment_id = %s",
            [damaged, file.pk],
        )
        immediate()
        cursor.execute("ALTER TABLE attachments_attachmentblob ENABLE TRIGGER USER")
        cursor.execute("SELECT referrals_source_verified(%s)", [source.pk])
        assert not cursor.fetchone()[0]
    assert withdrawn(source.pk) and not ready(source)
    with CaptureQueriesContext(connection) as queries:
        assert read.for_withdrawal(viewer_signer, sent.case_id, source.pk) is None
    assert "sha256" not in str(list(queries))
    assert locked(viewer_signer, sent.case_id, source.pk) is None


def test_evidence_binds_the_exact_decision_and_rejects_a_mismatched_file(
    signed_send, supervisor, viewer_signer
):
    sent = signed_send
    source = sources.upload(**intake(supervisor, sent))
    decision = sources.withdraw(**action(supervisor, sent))
    before = read.for_withdrawal(viewer_signer, sent.case_id, source.pk)
    immediate()
    # Simulate a damaged reference. The protected decision normally cannot be changed.
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE referrals_sourcewithdrawal DISABLE TRIGGER USER")
        cursor.execute(
            "UPDATE referrals_sourcewithdrawal SET id = id + 1 WHERE id = %s", [decision.pk]
        )
        immediate()
        cursor.execute("ALTER TABLE referrals_sourcewithdrawal ENABLE TRIGGER USER")
        after = read.for_withdrawal(viewer_signer, sent.case_id, source.pk)
        assert before.binding != after.binding
        cursor.execute("ALTER TABLE attachments_attachment DISABLE TRIGGER USER")
        cursor.execute(
            "UPDATE attachments_attachment SET withdrawn_at = withdrawn_at + interval '1 second' "
            "WHERE owner_type = 'referrals.source' AND owner_id = %s",
            [str(source.pk)],
        )
        immediate()
        cursor.execute("ALTER TABLE attachments_attachment ENABLE TRIGGER USER")
    assert not withdrawn(source.pk) and not ready(source)
    assert read.for_withdrawal(viewer_signer, sent.case_id, source.pk) is None
    assert locked(viewer_signer, sent.case_id, source.pk) is None
