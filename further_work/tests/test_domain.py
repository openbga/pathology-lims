"""Ordering, cancellation and provenance on synthetic cases."""

import uuid
from datetime import timedelta
from importlib import import_module

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, ProgrammingError, connection, transaction

from cases.status import CANCELLED, status_of
from cases.tests.issued import cancel_case
from catalog.selectors import current_revision
from catalog.services import create_stain, update_case_type, update_stain
from core.models import AuditEvent
from further_work import history, selectors, services
from further_work.models import Event, EventKind, Kind, Order
from further_work.status import FURTHER_WORK, outstanding, work_count
from histology.checking import handoffs, histology_work, mark_ready_again, send_back
from histology.status import READY_FOR_REVIEW
from reports.tests.conftest import *  # noqa: F403 - use the existing assigned slide case

pytestmark = pytest.mark.django_db


def placement(case, slide, actor, **values):
    choices = selectors.options(actor, case.pk)
    return {
        "actor": actor,
        "case_id": case.pk,
        "token": choices.token,
        "source": f"block:{slide.block_id}",
        "kind": Kind.LEVEL,
        "revision_id": slide.stain_revision_id,
        "reason": "Additional work requested at review.",
    } | values


def action(actor, order, name):
    detail = selectors.detail(actor, order.case_id, order.pk)
    return dict(actor=actor, case_id=order.case_id, order_id=order.pk, token=detail.tokens[name])


def return_to_review(case, signer, bench):
    """Complete a handoff without changing the material or the case's final stage."""
    prior = histology_work(case.pk)
    sent = send_back(
        actor=signer,
        case_id=case.pk,
        seen_handoffs=handoffs(case.pk),
        seen_work=prior,
        reason="Review the original material.",
    )
    mark_ready_again(actor=bench, case_id=case.pk, send_back_id=sent.pk)
    assert status_of(signer, case) == READY_FOR_REVIEW
    assert histology_work(case.pk) == prior


def test_handoff_invalidates_single_order_review_but_keeps_exact_retry(
    slide_case, signer, histotechnologist
):
    case, source = slide_case
    stale = placement(case, source, signer)
    return_to_review(case, signer, histotechnologist)
    with pytest.raises(ValidationError) as refusal:
        services.place(**stale)
    assert refusal.value.code == "changed"
    assert not Order.objects.exists()

    fields = placement(case, source, signer)
    order = services.place(**fields)
    services.cancel(**action(signer, order, "cancel"), reason="Withdraw this request.")
    stale = placement(case, source, signer)
    return_to_review(case, signer, histotechnologist)
    with pytest.raises(ValidationError) as refusal:
        services.place(**stale)
    assert refusal.value.code == "changed"
    assert services.place(**fields) == order
    assert Order.objects.get() == order
    assert AuditEvent.objects.filter(action="further_work.ordered").count() == 1


def test_place_cancel_replace_and_exact_retries(slide_case, signer, histotechnologist):
    case, slide = slide_case
    fields = placement(case, slide, signer, source=f"slide:{slide.pk}")
    order = services.place(**fields)
    assert order.part_id == slide.part_id and order.slide_id == slide.pk and order.block_id is None
    assert order.sequence == 1 and order.assignment.pathologist_id == signer.pk
    assert order.checksum == slide.stain_revision.data_sha256 and order.target_id is None
    assert services.place(**fields) == order
    with pytest.raises(ValidationError):
        services.place(**(fields | {"reason": "A different submission."}))
    assert status_of(signer, case) == FURTHER_WORK
    assert work_count(case.pk) == 1
    assert list(outstanding()) == [order]
    detail = selectors.detail(histotechnologist, case.pk, order.pk)
    assert detail.source == f"{case.number}-A1-1"
    assert detail.next_output == f"{case.number}-A1-2"
    assert detail.stain.sequence == 1 and detail.outstanding and set(detail.tokens) == {"produce"}
    stale = placement(case, slide, signer)
    cancel = action(signer, order, "cancel")
    with pytest.raises(ValidationError):
        services.cancel(**cancel, reason=" ")
    event = services.cancel(**cancel, reason="Wrong material selected.")
    assert services.cancel(**cancel, reason=event.reason) == event
    assert event.kind == EventKind.CANCELLED
    assert not outstanding().exists() and work_count(case.pk) == 2
    assert status_of(signer, case) == READY_FOR_REVIEW
    with pytest.raises(ValidationError):
        services.place(**stale)
    replacement = services.place(**placement(case, slide, signer, replaces_id=order.pk))
    newer, earlier = selectors.history(signer, case.pk)
    assert earlier.replacement_id == replacement.pk and newer.replaces_id == order.pk
    assert not earlier.tokens and earlier.events[0].reason == event.reason
    assert newer.number == f"{case.number}-FWORK-2"
    events = AuditEvent.objects.filter(object_type__startswith="further_work.")
    assert events.count() == 3
    assert all(row.actor_id == signer.pk and "patient" not in row.after for row in events)
    assert events.get(action="further_work.cancelled").reason == event.reason


def test_only_responsible_pathologist_may_order_or_cancel(
    slide_case, signer, make_user, billing, pathologist, supervisor, clinic
):
    case, slide = slide_case
    fields = placement(case, slide, signer)
    for denied in (make_user("administrator", "admin"), billing, pathologist, supervisor):
        assert selectors.options(denied, case.pk) is None
        with pytest.raises((PermissionDenied, ValidationError)):
            services.place(**(fields | {"actor": denied}))
    client = make_user("client-user", client=clinic)
    with pytest.raises(PermissionDenied):
        selectors.history(client, case.pk)
    with pytest.raises(PermissionDenied):
        services.place(**(fields | {"actor": client}))
    order = services.place(**fields)
    cancel = action(signer, order, "cancel")
    assert not selectors.detail(pathologist, case.pk, order.pk).tokens
    signer.groups.clear()
    with pytest.raises(PermissionDenied):
        services.cancel(**cancel, reason="No role.")
    assert not order.events.exists()


def test_validation_frozen_revision_and_stale_choices(slide_case, signer, supervisor, pas):
    case, slide = slide_case
    other = create_stain(actor=supervisor, code="EX", name="Example procedure", kind="other")
    assert all(x.stain.stain_id != other.pk for x in selectors.options(signer, case.pk).revisions)
    for changes in (
        {"kind": Kind.UNSTAINED},
        {"kind": Kind.IHC},
        {"kind": "other"},
        {"reason": ""},
        {"reason": "x" * 1001},
        {"revision_id": True},
        {"source": "slide:0"},
        {"source": "block:0001"},
        {"target_id": 99999},
    ):
        with pytest.raises(ValidationError):
            services.place(**placement(case, slide, signer, **changes))
    request = placement(
        case, slide, signer, kind=Kind.SPECIAL, revision_id=current_revision(pas).pk
    )
    update_stain(
        actor=supervisor,
        stain_id=pas.pk,
        expected_revision=pas.revision,
        reason="Revised catalog wording.",
        name="Revised example",
    )
    with pytest.raises(ValidationError):
        services.place(**request)
    with pytest.raises(ValidationError):
        services.place(**(request | {"revision_id": current_revision(pas).pk}))
    assert not Order.objects.exists()


def test_cancellation_or_reclassification_preserves_history(slide_case, signer, supervisor):
    case, slide = slide_case
    order = services.place(**placement(case, slide, signer))
    update_case_type(
        actor=supervisor,
        case_type_id=case.case_type_id,
        expected_revision=case.case_type.revision,
        reason="Updated example type.",
        kind="consultation",
    )
    assert selectors.options(signer, case.pk) is None
    services.cancel(**action(signer, order, "cancel"), reason="Request withdrawn.")
    update_case_type(
        actor=supervisor,
        case_type_id=case.case_type_id,
        expected_revision=case.case_type.revision + 1,
        reason="Restored example type.",
        kind="surgical",
    )
    other = services.place(**placement(case, slide, signer))
    token = action(signer, other, "cancel")
    cancel_case(actor=supervisor, case_id=case.pk, reason="Duplicate case.")
    assert status_of(signer, case) == CANCELLED
    assert not outstanding().exists()
    with pytest.raises(ValidationError):
        services.cancel(**token, reason="Too late.")
    detail = selectors.detail(signer, case.pk, other.pk)
    assert detail.cancellation_id and not detail.tokens and detail.status == "Case cancelled"


def test_order_and_history_commit_with_audit(slide_case, signer, monkeypatch):
    case, slide = slide_case
    fields = placement(case, slide, signer)

    def fail(**kwargs):
        raise RuntimeError("Audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(history, "record_event", fail)
        with pytest.raises(RuntimeError, match="Audit unavailable"):
            services.place(**fields)
    assert not Order.objects.exists()
    order = services.place(**fields)
    monkeypatch.setattr(history, "record_event", fail)
    with pytest.raises(RuntimeError, match="Audit unavailable"):
        services.cancel(**action(signer, order, "cancel"), reason="Withdraw request.")
    assert not Event.objects.exists()
    assert list(outstanding()) == [order]


def test_postgresql_guards_order_and_event_ancestry(slide_case, signer, histotechnologist):
    case, slide = slide_case
    order = services.place(**placement(case, slide, signer))
    fields = dict(
        order=order,
        patient_id=case.patient_id,
        actor=histotechnologist,
        slide=slide,
        sequence=1,
        kind=EventKind.OUTPUT,
    )
    for changes in (
        {},
        {"kind": EventKind.COMPLETED},
        {
            "kind": EventKind.CANCELLED,
            "reason": "Backdate.",
            "actor": signer,
            "slide": None,
            "recorded_at": order.ordered_at - timedelta(seconds=1),
        },
        {"kind": EventKind.CANCELLED, "reason": "X"},
        {"sequence": 2},
        {"slide": None, "output_number": 1},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Event.objects.create(**(fields | changes))
    original = dict(
        case_id=case.pk,
        part_id=slide.part_id,
        block_id=slide.block_id,
        kind=Kind.LEVEL,
        stain_revision_id=slide.stain_revision_id,
        checksum=order.checksum,
        ordered_by=signer,
        reason="Example",
        assignment_id=order.assignment_id,
        sequence=2,
        patient_id=case.patient_id,
        submission_id=uuid.uuid4(),
    )
    for changes in (
        {"slide_id": slide.pk},
        {"sequence": 3},
        {"checksum": "b" * 64},
        {"kind": Kind.SPECIAL},
        {"ordered_by": histotechnologist},
        {"part_id": 999999},
        {"patient_id": 999999},
        {"replaces": order},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Order.objects.create(**(original | changes))
    event = services.cancel(**action(signer, order, "cancel"), reason="No longer needed.")
    for record in (order, event):
        rows = type(record).objects.filter(pk=record.pk)
        with pytest.raises(ProgrammingError, match="Historical records"), transaction.atomic():
            rows.update(reason="Changed")
        with (
            pytest.raises(ProgrammingError, match="Historical records"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {record._meta.db_table} WHERE id=%s", [record.pk])
    assert Event.objects.count() == Order.objects.count() == 1


def test_history_guards_cannot_be_removed_after_use(slide_case, signer):
    case, slide = slide_case
    services.place(**placement(case, slide, signer))
    for sql in (
        import_module("further_work.migrations.0002_history").DROP,
        import_module("further_work.migrations.0001_initial").REVERSE_GUARD,
    ):
        with (
            pytest.raises(DatabaseError, match="history must be retained"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql)
