"""An independent writer must not bypass the material and history checks."""

from contextlib import contextmanager
from importlib import import_module
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import F
from django.utils import timezone

from cases.models import Case, CorrectionKind
from cases.tests.test_correction_database import record
from custody import events
from custody.models import Action
from custody.tests.helpers import location, scope
from further_work import services as orders
from further_work.models import Event, EventKind, Kind, Order
from further_work.tests.test_domain import action, placement
from histology.models import Block, Slide
from histology.tests.test_staining_services import stain
from processing import models as processors
from processing.tests import helpers as processing
from processing.tests.test_requisition_storage import _match
from referrals import dispatch, returns
from referrals.models import DispatchLine
from reports.models import ReportVersion
from reports.tests.conftest import sign
from requisitions.models import Decision, RejectedPart
from requisitions.tests.conftest import reason as reason
from requisitions.tests.helpers import raised
from stain_runs import models as stainers
from stain_runs.tests import helpers as staining
from stain_runs.tests.conftest import *  # noqa: F403
from stain_runs.tests.test_storage import _raw_attempt
from stations.models import Inventory, Scan
from stations.tests.helpers import scan, start, target

from .test_dispatch import decision, immediate, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside
from .test_dispatch_storage import _entry, _new, _sent

pytestmark = pytest.mark.django_db


@contextmanager
def refused(rule):
    with pytest.raises(IntegrityError) as error, transaction.atomic():
        yield
    assert error.value.__cause__.diag.constraint_name == f"referrals_{rule}"


def direct_cancel(case):
    change = record(case, kind=CorrectionKind.CANCEL, fields=["cancelled_at"])
    Case.objects.filter(pk=case.pk).update(
        cancelled_at=change.recorded_at, revision=F("revision") + 1
    )


def test_closure_checks_the_line_and_the_actual_part(case, material, supervisor, outside, reason):
    part = material.part
    with refused("active_case"):
        request = _new(case, outside)
        _entry(request, supervisor)
        sent = _sent(supervisor, case, material.block, outside.location_revision_id)
        direct_cancel(case)
        DispatchLine.objects.create(
            dispatch=request, sent=sent, part=part, kind="block", item_id=material.block.pk
        )
    dispatch.send(**sending(supervisor, case, outside, material.direct))
    with refused("case"):
        direct_cancel(case)
    issue = raised(supervisor, case, reason, part)
    with refused("part"):
        rejection = Decision.objects.create(
            deficiency=issue,
            outcome="reject",
            parts=[part.designator],
            reviewed_material=True,
            note="Reviewed",
            condition="Synthetic",
            disposition="Returned",
            decided_by=supervisor,
        )
        RejectedPart.objects.create(part=part, decision=rejection)
    assert not RejectedPart.objects.exists()
    immediate()


def test_no_cut_withdrawal_embedding_or_slide_step(case, supervisor, material, outside, inside):
    block, slide, direct = material.uncut, material.slide, material.direct
    stain(supervisor, case, slide)
    request = dispatch.send(**sending(supervisor, case, outside, block, direct, slide.block))
    with refused("withdrawal"):
        Block.objects.filter(pk=block.pk).update(
            withdrawn_at=timezone.now(),
            withdrawn_by=supervisor,
            withdrawn_reason="Example",
            revision=F("revision") + 1,
        )
    with refused("cut"):
        Slide.objects.create(
            part=block.part, block=block, number=1, kind="unstained", cut_by=supervisor
        )
    with refused("embedding"):
        processors.Embedding.objects.create(
            actor=supervisor, block=block, case=case, submission_id=uuid4()
        )
    checked = dict(checked_at=timezone.now(), checked_by=supervisor)
    with refused("slide"):
        Slide.objects.filter(pk=slide.pk).update(**checked)
    for change in (
        dict(stained_at=timezone.now(), stained_by=supervisor),
        dict(rejected_at=timezone.now(), rejected_by=supervisor, rejected_reason="Example"),
    ):
        with refused("slide"):
            Slide.objects.filter(pk=direct.pk).update(**change, revision=F("revision") + 1)
    for index in range(3):
        returns.scan(**scanning(supervisor, request, inside, position=index))
    dispatch.send(**sending(supervisor, case, outside, slide))
    with refused("slide"):
        Slide.objects.filter(pk=slide.pk).update(**checked)
    immediate()


def test_inventory_check_and_confirmed_pair_need_every_required_item(
    supervisor, case, material, outside
):
    user = supervisor
    inventory = start(user, case)
    counted = scan(user, target(case, "assembly"), f"{case.number}-A-1")
    pair = target(case, "microtomy", material.block)
    parent = scan(user, pair, f"{case.number}-A1")
    child = scan(user, pair, f"{case.number}-A1-2", parent.confirmed)
    dispatch.send(**sending(user, case, outside, material.slide, material.block))

    listed = Inventory.objects.get(pk=inventory)
    with refused("inventory"):
        Inventory.objects.create(
            actor=user,
            case=case,
            submission_id=uuid4(),
            slide_ids=listed.slide_ids,
            material=listed.material,
        )
    for result, outcome in ((counted, "already"), (child, "matched")):
        duplicate = Scan.objects.get(pk=result.scan_id)
        duplicate.pk = None
        duplicate.submission_id = uuid4()
        duplicate.outcome = outcome
        duplicate.scanned_at = timezone.now()
        with refused("match"):
            duplicate.save(force_insert=True)
    immediate()


def test_new_run_rosters_cannot_acquire_an_out_item(supervisor, case, material, outside, roster):
    for models, run, item, name in (
        (processors, processing, material.block, "processing_roster"),
        (stainers, staining, roster[0], "stain_roster"),
    ):
        pk = run.start(supervisor, item)
        header = models.Run.objects.values().get(pk=pk)
        for key in ("id", "started_at", "submission_id"):
            del header[key]
        row = models.Expected.objects.get(run_id=pk)
        dispatch.send(**sending(supervisor, case, outside, item))
        with refused(name):
            row.pk = None
            row.run = models.Run.objects.create(**header, submission_id=uuid4())
            row.save(force_insert=True)
    immediate()


@pytest.mark.parametrize("count", [False, True])
def test_prior_processing_match_does_not_allow_new_work(supervisor, case, material, outside, count):
    pk = processing.start(supervisor, material.block)
    row = processors.Expected.objects.get(run_id=pk)
    with refused("processing_count" if count else "processing_attempt"):
        scan_id = _match(supervisor, row)
        if count:
            attempt = processors.Attempt.objects.create(expected=row, scan_id=scan_id)
        dispatch.send(**sending(supervisor, case, outside, material.block))
        if count:
            processors.Member.objects.create(expected=row, attempt=attempt)
        else:
            processors.Attempt.objects.create(expected=row, scan_id=scan_id)
    assert not DispatchLine.objects.exists() and not Scan.objects.exists()


@pytest.mark.parametrize("count", [False, True])
def test_prior_staining_match_does_not_allow_new_work(supervisor, case, roster, outside, count):
    slide = roster[0]
    pk = staining.start(supervisor, slide)
    fields = staining.scan_args(supervisor, pk, slide)
    # Simulate a writer interleaving the otherwise atomic scan, attempt and membership.
    with refused("stain_count" if count else "stain_attempt"):
        values = _raw_attempt(supervisor, fields)
        if count:
            attempt = stainers.Attempt.objects.create(**values)
        dispatch.send(**sending(supervisor, case, outside, slide))
        if count:
            stainers.Member.objects.create(expected=attempt.expected, attempt=attempt, slide=slide)
        else:
            stainers.Attempt.objects.create(**values)
    assert not DispatchLine.objects.exists() and not Scan.objects.exists()


@pytest.mark.usefixtures("renderer")
def test_no_order_or_reopening_while_source_out(
    slide_case, signer, supervisor, outside, histotechnologist
):
    case, slide = slide_case
    sign(signer, case)
    order = orders.place(
        **placement(
            case,
            slide,
            signer,
            target_id=ReportVersion.objects.get().pk,
            kind=Kind.UNSTAINED,
            revision_id=None,
        )
    )
    orders.produce(**action(histotechnologist, order, "produce"))
    dispatch.send(**sending(supervisor, case, outside, slide.block))
    with refused("order"):
        Order.objects.create(
            case=case,
            part_id=slide.part_id,
            block_id=slide.block_id,
            kind=Kind.UNSTAINED,
            target=order.target,
            ordered_by=signer,
            patient_id=case.patient_id,
            reason="Example",
            sequence=2,
            submission_id=uuid4(),
        )
    with refused("order_step"):
        Event.objects.create(
            order=order,
            patient_id=case.patient_id,
            sequence=3,
            actor=signer,
            kind=EventKind.INVALIDATED,
            output_number=1,
            reason="Example",
        )
    immediate()


@pytest.mark.parametrize("void", [False, True])
def test_no_correction_or_removal_of_the_resolution(
    case, material, supervisor, inside, outside, void
):
    user, item = supervisor, material.direct
    other = location(user).revisions.get()
    request = dispatch.send(**sending(user, case, outside, item))
    if void:
        dispatch.void(**decision(user, request, "void"))
    else:
        returns.scan(**scanning(user, request, inside))
    immediate()
    selected = scope(case, item)
    seen = events.position(**selected)
    with refused("resolution"):
        events.append(
            actor=user,
            **selected,
            action=Action.CORRECTED,
            seen=seen,
            destination_id=other.pk,
            handler_id=seen.handler_id,
            reason="Example",
            submission_id=uuid4(),
        )
    with (
        pytest.raises(DatabaseError, match="must be retained"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(import_module("referrals.migrations.0003_internal_work").DROP)
    assert events.position(**selected).previous_id == seen.previous_id
    immediate()
