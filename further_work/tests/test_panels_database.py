"""PostgreSQL keeps every reviewed position and the audit of each decision."""

import uuid
from importlib import import_module

import pytest
from django.db import DatabaseError, IntegrityError, ProgrammingError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import AuditEvent
from further_work import history, selectors, services
from further_work.models import Order, PanelOrder
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import *  # noqa: F403
from reports.tests.conftest import sign
from reports.tests.test_database import at_commit, run

from .test_domain import placement
from .test_panels import marker_change, requested, revise
from .test_panels import panel as panel
from .test_queues import make_ready as make_ready

pytestmark = pytest.mark.django_db


def batch_for(panel, source, **changes):
    part = source.part
    procedure = part.procedure
    fields = dict(
        part_id=part.pk,
        part_revision=part.revision,
        procedure_id=procedure.pk,
        procedure_revision=procedure.revision,
        procedure_name=procedure.name,
        procedure_code=procedure.code,
        panel_revision=panel,
        submission_id=uuid.uuid4(),
    )
    return PanelOrder.objects.create(**(fields | changes))


def member_for(case, source, batch, position, target=None, **changes):
    revision = batch.panel_revision.members.get(position=position).stain_revision
    fields = dict(
        case_id=case.pk,
        part_id=source.part_id,
        block_id=source.block_id,
        assignment_id=case.assignments.get().pk if target is None else None,
        target_id=target,
        kind=revision.data["stain"]["kind"],
        stain_revision_id=revision.pk,
        checksum=revision.data_sha256,
        sequence=position,
        reason="Review together.",
        panel_order=batch,
        panel_position=position,
        submission_id=uuid.uuid4(),
        patient_id=case.patient_id,
    )
    return fields | changes


def test_panel_placement_refuses_stale_facts_and_reactivated_catalog(slide_case, panel, supervisor):
    _, source = slide_case
    for changes in (
        {"part_revision": 9},
        {"procedure_revision": 9},
        {"procedure_code": "OTHER"},
        {"procedure_name": "Different"},
    ):
        with pytest.raises(IntegrityError, match="procedure"), transaction.atomic():
            batch_for(panel, source, **changes)
    member = panel.members.first().stain_revision
    retired = marker_change(supervisor, member.stain, is_active=False)
    with pytest.raises(IntegrityError, match="markers"), transaction.atomic():
        batch_for(panel, source)
    marker_change(supervisor, retired, is_active=True)
    with pytest.raises(IntegrityError, match="markers"), transaction.atomic():
        batch_for(panel, source)
    revise(supervisor, panel, is_active=False)
    with pytest.raises(IntegrityError, match="current active panel"), transaction.atomic():
        batch_for(panel, source)
    assert not PanelOrder.objects.exists()


def test_no_empty_incomplete_mixed_or_unaudited_panel(slide_case, panel, signer):
    case, source = slide_case
    for variation in ("empty", "partial", "gap", "source", "reason", "audit", "reverse"):
        with pytest.raises(IntegrityError, match="complete panel"), transaction.atomic():
            batch = batch_for(panel, source)
            first, second = (member_for(case, source, batch, index) for index in (1, 2))
            if variation == "reverse":
                first, second = second | {"sequence": 1}, first | {"sequence": 2}
            if variation != "empty":
                history.record_order(signer, **first)
            if variation == "gap":
                history.record_order(
                    signer, **(second | {"panel_order": None, "panel_position": None})
                )
                second.update(sequence=3, submission_id=uuid.uuid4())
            elif variation == "source":
                second.update(block_id=None, slide_id=source.pk)
            elif variation == "reason":
                second["reason"] = "Different decision."
            if variation == "audit":
                Order.objects.create(ordered_by=signer, **second)
            elif variation not in ("empty", "partial"):
                history.record_order(signer, **second)
            at_commit("further_panel_complete")
    assert not Order.objects.exists() and not PanelOrder.objects.exists()


def test_members_cannot_be_borrowed_or_attached_later(slide_case, signer, panel, make_ready):
    case, source = slide_case
    other, other_source = make_ready()
    with transaction.atomic():
        batch = batch_for(panel, source)
        first = member_for(case, source, batch, 1)
        for changes in (
            {"panel_position": 2},
            {"panel_position": 3},
            {"panel_position": None},
            {"panel_order": None},
            {"submission_id": batch.submission_id},
            {"assignment_id": None, "target_id": 12},
            {"checksum": "0" * 64},
            member_for(other, other_source, batch, 1),
        ):
            with pytest.raises(IntegrityError), transaction.atomic():
                history.record_order(signer, **(first | changes))
        history.record_order(signer, **first)
        history.record_order(signer, **member_for(case, source, batch, 2))
        at_commit("further_panel_complete")
    with pytest.raises(IntegrityError), transaction.atomic():
        history.record_order(signer, **member_for(case, source, batch, 1, sequence=3))
    with pytest.raises(ProgrammingError, match="Historical records"), transaction.atomic():
        PanelOrder.objects.filter(pk=batch.pk).update(procedure_name="Changed")
    with pytest.raises(ProgrammingError, match="Historical records"), transaction.atomic():
        Order.objects.filter(panel_order=batch).update(panel_position=None, panel_order=None)
    with pytest.raises(ProgrammingError, match="Historical records"), transaction.atomic():
        run("DELETE FROM further_work_panelorder WHERE id=%s", [batch.pk])


def test_signed_orders_cannot_mix_authorized_staff_or_versions(
    slide_case, signer, viewer_signer, panel, synthetic_pdf
):
    from reports.tests.addenda import addendum

    case, source = slide_case
    first = sign(signer, case)
    second = addendum(signer, case, first)
    for actor, target in ((viewer_signer, first), (signer, second)):
        with pytest.raises(IntegrityError, match="complete panel"), transaction.atomic():
            batch = batch_for(panel, source)
            history.record_order(signer, **member_for(case, source, batch, 1, first.pk))
            history.record_order(actor, **member_for(case, source, batch, 2, target.pk))
            at_commit("further_panel_complete")


def test_an_order_audit_alone_keeps_the_panel_guard(signer):
    AuditEvent.objects.create(
        actor=signer,
        action="further_work.ordered",
        object_type="further_work.order",
        object_id="1",
        after={"panel_order": 1},
    )
    with pytest.raises(DatabaseError, match="history must be retained"), transaction.atomic():
        run(import_module("further_work.migrations.0003_panel_orders").DROP)


@pytest.mark.django_db(transaction=True)
def test_empty_panel_rollback_preserves_singles_and_used_panel_cannot_be_reversed(
    slide_case, signer, panel
):
    case, source = slide_case
    order = services.place(**placement(case, source, signer))
    executor = MigrationExecutor(connection)
    original = executor.loader.graph.leaf_nodes()
    old = [("further_work", "0002_history")]
    try:
        previous = executor.migrate(old)
        assert PanelOrder._meta.db_table not in connection.introspection.table_names()
        assert previous.apps.get_model("further_work", "Order").objects.get().pk == order.pk
    finally:
        MigrationExecutor(connection).migrate(original)
    assert selectors.detail(signer, case.pk, order.pk).panel is None
    batch = services.place_panel(**requested(case, source, signer, panel))
    try:
        with pytest.raises(DatabaseError, match="history must be retained"):
            MigrationExecutor(connection).migrate(old)
    finally:
        MigrationExecutor(connection).migrate(original)
    assert len(selectors.detail(signer, case.pk, batch[0].pk).panel.orders) == 2
