"""The waiting writer reads the current item after the case lock is released."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F
from django.utils import timezone

from accounts.acting import close_access
from cases import corrections
from cases.tests import issued
from cases.tests.test_cancellation_and_files_take_turns import other_connection
from histology.models import Block, Slide
from histology.services import withdraw_block
from histology.tests.test_staining_services import stain
from processing.tests import helpers as processing
from referrals import dispatch, returns
from referrals.models import Dispatch
from requisitions.tests.test_concurrency import in_order
from stations.models import Scan
from stations.services import verify
from stations.tests.conftest import *  # noqa: F403
from stations.tests.helpers import scan_args, target

from .test_dispatch import inside as inside
from .test_dispatch import outside as outside
from .test_dispatch import scanning, sending
from .test_internal_work import withdrawal

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("send_first", [True, False])
def test_dispatch_and_withdrawal_cannot_both_succeed(
    supervisor, case, material, outside, send_first
):
    block = material.uncut
    send = partial(dispatch.send, **sending(supervisor, case, outside, block))
    withdraw = partial(withdraw_block, **withdrawal(supervisor, case, block))
    if send_first:
        assert in_order(send, withdraw).code == "out"
    else:
        in_order(withdraw, send)
    block.refresh_from_db()
    assert block.is_withdrawn is not send_first and Dispatch.objects.exists() is send_first


def test_case_cancellation_waits_for_send_and_for_return(
    case, material, supervisor, outside, inside
):
    send = partial(dispatch.send, **sending(supervisor, case, outside, material.slide))
    cancel = partial(
        corrections.cancel_case,
        actor=supervisor,
        case_id=case.pk,
        reason="Example duplicate.",
        shown=issued.case_evidence(supervisor, case.pk, form="cancel"),
    )
    assert in_order(send, cancel).code == "out"
    receive = partial(returns.scan, **scanning(supervisor, Dispatch.objects.get(), inside))
    in_order(receive, cancel, refusal=None)
    case.refresh_from_db()
    assert case.cancelled_at


@pytest.mark.parametrize("run", [True, False])
def test_waiting_scan_records_only_a_stale_observation(
    histotechnologist, supervisor, case, material, outside, run
):
    block, actor = material.uncut, histotechnologist
    if run:
        pk = processing.start(actor, block)
        check = partial(processing.services.scan, **processing.scan_args(actor, pk))
    else:
        selected = target(case, "embedding", block)
        check = partial(verify, **scan_args(actor, selected, f"{case.number}-A2"))
    send = partial(dispatch.send, **sending(supervisor, case, outside, block))
    assert in_order(send, check, refusal=None).outcome == "stale"
    assert Scan.objects.get().custody.action == "observed"


def test_role_loss_precedes_availability_refusal(
    histotechnologist, supervisor, case, material, outside
):
    dispatch.send(**sending(supervisor, case, outside, material.direct))

    def revoke():
        close_access([histotechnologist.pk])
        histotechnologist.groups.clear()

    change = partial(stain, histotechnologist, case, material.direct)
    in_order(revoke, change, refusal=PermissionDenied)
    material.direct.refresh_from_db()
    assert not material.direct.stained_at


def test_direct_writer_does_not_wait_in_reverse_order(case, supervisor, material, outside):
    block = material.uncut
    # Direct insertion owns no case lock. It must leave the case-first sender
    # free to finish and must refuse after that send becomes visible.
    write = partial(
        Slide.objects.create,
        block=block,
        part=material.part,
        number=1,
        cut_by=supervisor,
        kind="unstained",
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            dispatch.send(**sending(supervisor, case, outside, block))
            pending = pool.submit(other_connection, write)
            with pytest.raises(OperationalError) as busy:
                pending.result(timeout=10)
            assert busy.value.__cause__.sqlstate == "55P03"
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        write()
    assert error.value.__cause__.diag.constraint_name == "referrals_cut"
    assert not Slide.objects.filter(block=block).exists()


def test_sender_waits_for_a_direct_withdrawal(case, supervisor, material, outside):
    block = material.uncut
    write = partial(
        Block.objects.filter(pk=block.pk).update,
        withdrawn_by=supervisor,
        withdrawn_reason="Example",
        withdrawn_at=timezone.now(),
        revision=F("revision") + 1,
    )
    send = partial(dispatch.send, **sending(supervisor, case, outside, block))
    in_order(write, send)
    block.refresh_from_db()
    assert block.is_withdrawn and not Dispatch.objects.exists()
