"""The database requires a complete, attributable return with each outgoing handling."""

from datetime import timedelta
from importlib import import_module
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from cases.days import laboratory_date, laboratory_zone
from cases.models import Part
from consultations import return_selectors as selectors
from consultations import returns
from consultations.models import (
    ReceiptLine,
    ReturnBatch,
    ReturnLine,
    ReturnRevision,
    SourceRevision,
)
from core.models import AuditEvent
from custody import events
from custody.models import Action, CustodyEvent
from custody.tests.helpers import edit, location, scope
from histology.models import Slide
from histology.tests.test_staining_services import reject
from referrals.models import Dispatch, DispatchLine
from referrals.tests.test_dispatch_storage import _entry, _sent
from stations.models import Inventory

from .arrivals import consultation_args as consultation_args
from .return_helpers import cancel, commit_checks, submit
from .return_helpers import mixed as mixed
from .return_helpers import outside as outside
from .return_helpers import referral as referral

pytestmark = pytest.mark.django_db


def batch(outside, **changes):
    source = SourceRevision.objects.get()
    values = dict(
        source=source,
        confirmed_client_id=source.client_id,
        item_count=1,
        location_revision=outside.revisions.get(revision=outside.revision),
    )
    return ReturnBatch.objects.create(**(values | changes))


def entry(header, user, **changes):
    values = dict(
        batch=header,
        sequence=1,
        action="returned",
        actor=user,
        patient_id=header.source.consultation.case.patient_id,
        submission_id=uuid4(),
        returned_on=laboratory_date(timezone.now()),
        time_zone=laboratory_zone().key,
        carrier="Example courier",
    )
    return ReturnRevision.objects.create(**(values | changes))


def test_return_header_and_revision_require_exact_facts(
    mixed, outside, supervisor, receiving_location, other_clinic, billing
):
    cancel(supervisor, mixed)
    commit_checks()
    for changes in (
        {"confirmed_client_id": other_clinic.pk},
        {"item_count": 0},
        {"location_revision": receiving_location.revisions.get()},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            batch(outside, **changes)
    with pytest.raises(IntegrityError, match="complete roster"), transaction.atomic():
        batch(outside)
        commit_checks()
    for changes in (
        {"actor": billing},
        {"patient_id": 2**62},
        {"sequence": 2},
        {"reason": "Original reason."},
        {"returned_on": laboratory_date(timezone.now()) - timedelta(days=5)},
        {"returned_on": laboratory_date(timezone.now()) + timedelta(days=5)},
        {"time_zone": "Unknown/Unknown"},
        {"carrier": "  "},
        {"carrier": "Wrong\tname"},
        {"recorded_at": timezone.now() - timedelta(days=1)},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            entry(batch(outside), supervisor, **changes)
    old = outside.revisions.get()
    edit(supervisor, outside, is_active=False)
    with pytest.raises(IntegrityError, match="current outside"), transaction.atomic():
        batch(outside, location_revision=old)
    assert not ReturnBatch.objects.exists()


def test_no_orphan_unreviewed_entry_or_cross_item_custody(
    mixed, supervisor, outside, accessioner, make_user
):
    slide = Slide.objects.get()
    dest = outside.revisions.get()
    receipt = ReceiptLine.objects.get(slide=slide)
    other = ReceiptLine.objects.get(block__isnull=False)
    rival = make_user("rival-return", "supervisor")
    another = location(supervisor, "RIVAL", "external").revisions.get()
    with pytest.raises(IntegrityError, match="eligible material"), transaction.atomic():
        _sent(supervisor, mixed, slide, dest.pk)
    reject(supervisor, mixed, slide)
    with pytest.raises(IntegrityError, match="eligible material"), transaction.atomic():
        _sent(supervisor, mixed, slide, dest.pk)
    cancel(supervisor, mixed)
    commit_checks()
    with pytest.raises(IntegrityError, match="Pair this custody send"), transaction.atomic():
        _sent(supervisor, mixed, slide, dest.pk)
        commit_checks()
    for wrong in ("item", "receipt", "actor", "role", "destination", "event"):
        with pytest.raises(IntegrityError), transaction.atomic():
            header = batch(outside)
            writer = accessioner if wrong == "role" else supervisor
            entry(header, writer)
            event = _sent(
                rival if wrong == "actor" else writer,
                mixed,
                slide,
                another.pk if wrong == "destination" else dest.pk,
            )
            ReturnLine.objects.create(
                batch=header,
                receipt=other if wrong == "item" else receipt,
                receipt_revision=(other if wrong == "receipt" else receipt).revisions.get(),
                sent=receipt.placement if wrong == "event" else event,
            )
    assert (
        not ReturnBatch.objects.exists()
        and not CustodyEvent.objects.filter(action=Action.SENT).exists()
    )


def test_manual_placement_and_correction_cannot_turn_a_receipt_into_a_sendout(
    mixed, supervisor, outside, receiving_location, referral
):
    slide = Slide.objects.get()
    group = Part.objects.get(containers=None)
    with pytest.raises(IntegrityError, match="as a referral"), transaction.atomic():
        reject(supervisor, mixed, slide, to_cut_again=False)
        request = Dispatch.objects.create(
            case_id=mixed.pk, laboratory_revision=referral, sequence=1, item_count=1
        )
        _entry(request, supervisor)
        event = _sent(supervisor, mixed, slide, referral.location_revision_id)
        DispatchLine.objects.create(
            dispatch=request,
            part=group,
            sent=event,
            kind="slide",
            item_id=slide.pk,
        )
    at = scope(mixed, group)
    with pytest.raises(IntegrityError, match="physical container"), transaction.atomic():
        events.append(
            actor=supervisor,
            **at,
            seen=events.position(**at),
            action=Action.PLACED,
            handler_id=supervisor.pk,
            destination_id=receiving_location.revisions.get().pk,
            submission_id=uuid4(),
        )
    at = scope(mixed, slide)
    for place in (None, outside.revisions.get().pk):
        with pytest.raises(IntegrityError, match="dedicated return"), transaction.atomic():
            seen = events.position(**at)
            events.append(
                actor=supervisor,
                **at,
                seen=seen,
                action=Action.CORRECTED,
                handler_id=seen.handler_id,
                destination_id=place,
                submission_id=uuid4(),
                reason="Mistaken correction.",
            )
    cancel(supervisor, mixed)
    saved = returns.record(**submit(supervisor, mixed, outside))
    commit_checks()
    sent = saved.lines.get(receipt__slide=slide).sent
    with pytest.raises(IntegrityError, match="Only a void"), transaction.atomic():
        events.append(
            actor=supervisor,
            **at,
            seen=events.position(**at),
            action=Action.RETURNED,
            handler_id=supervisor.pk,
            received_by_id=supervisor.pk,
            destination_id=sent.source_id,
            submission_id=uuid4(),
        )
    with pytest.raises(IntegrityError, match="Only a void"), transaction.atomic():
        events.append(
            actor=supervisor,
            **at,
            seen=events.position(**at),
            action=Action.CORRECTED,
            handler_id=supervisor.pk,
            destination_id=sent.source_id,
            reason="Wrong entry.",
            submission_id=uuid4(),
        )
    with pytest.raises(IntegrityError, match="no longer available"), transaction.atomic():
        Inventory.objects.create(
            case_id=mixed.pk,
            submission_id=uuid4(),
            actor=supervisor,
            slide_ids=[slide.pk],
            material="a" * 64,
        )


def test_batch_and_custody_audit_are_all_or_nothing(mixed, supervisor, outside):
    cancel(supervisor, mixed)
    commit_checks()
    args = submit(supervisor, mixed, outside)
    before = AuditEvent.objects.count()
    for target in ("consultations.returns.record_event", "custody.events.record_event"):
        with pytest.raises(IntegrityError, match="audit"), transaction.atomic(), patch(target):
            returns.record(**args)
            commit_checks()
    with (
        pytest.raises(RuntimeError),
        patch.object(ReturnLine.objects, "bulk_create", side_effect=RuntimeError),
    ):
        returns.record(**args)
    assert not ReturnBatch.objects.exists() and not ReturnRevision.objects.exists()
    assert not CustodyEvent.objects.filter(action=Action.SENT).exists()
    assert AuditEvent.objects.count() == before
    returns.record(**args)
    commit_checks()
    [row] = selectors.options(supervisor, mixed.pk).batches
    void = dict(
        actor=supervisor,
        case_id=mixed.pk,
        batch_id=row.pk,
        token=row.void_token,
        reason="Entered in error.",
    )
    with (
        pytest.raises(IntegrityError, match="every item"),
        transaction.atomic(),
        patch("consultations.returns._restore"),
    ):
        returns.void(**void)
        commit_checks()
    assert not selectors.owed(supervisor, mixed.pk).exists()
    assert ReturnRevision.objects.get().sequence == 1
    assert not CustodyEvent.objects.filter(action=Action.CORRECTED).exists()


def test_database_zone_refusal_is_a_date_error_only(mixed, supervisor, outside):
    cancel(supervisor, mixed)
    args = submit(supervisor, mixed, outside)
    # A zone accepted by the application can be unknown to PostgreSQL.
    with (
        patch("consultations.returns._date", return_value="Missing/Example"),
        pytest.raises(ValidationError) as refused,
    ):
        returns.record(**args)
    assert refused.value.message_dict == {"returned_on": [returns.DATE_ERROR]}
    with (
        patch.object(ReturnRevision.objects, "create", side_effect=IntegrityError("unrelated")),
        pytest.raises(IntegrityError, match="unrelated"),
    ):
        returns.record(**args)
    assert not ReturnBatch.objects.exists()
    assert not CustodyEvent.objects.filter(action=Action.SENT).exists()


def test_database_date_refusal_preserves_the_original_return(mixed, supervisor, outside):
    cancel(supervisor, mixed)
    saved = returns.record(**submit(supervisor, mixed, outside))
    [row] = selectors.options(supervisor, mixed.pk).batches
    change = dict(
        actor=supervisor,
        case_id=mixed.pk,
        batch_id=row.pk,
        token=row.correct_token,
        carrier="Corrected carrier",
        reason="Correct the entry.",
        returned_on=row.current.returned_on,
    )
    # Corrections use the original recording day in the original zone. Simulate
    # Python resolving that day one day later than PostgreSQL.
    later = row.current.returned_on + timedelta(days=1)
    with patch("consultations.returns.timezone", wraps=timezone) as clock:
        clock.localtime.side_effect = lambda moment, zone: (
            timezone.localtime(moment, zone) + timedelta(days=1)
        )
        with pytest.raises(ValidationError) as refused:
            returns.correct(**(change | {"returned_on": later}))
    assert refused.value.message_dict == {"returned_on": [returns.DATE_ERROR]}
    assert saved.revisions.get().pk == row.current.pk
    assert not AuditEvent.objects.filter(action="consultation.return_corrected").exists()
    assert not selectors.owed(supervisor, mixed.pk).exists()
    assert returns.correct(**change).sequence == 2
    assert CustodyEvent.objects.filter(action=Action.SENT).count() == 3
    commit_checks()


def test_revisions_are_immutable_and_void_is_final(mixed, supervisor, outside):
    cancel(supervisor, mixed)
    saved = returns.record(**submit(supervisor, mixed, outside))
    commit_checks()
    [row] = selectors.options(supervisor, mixed.pk).batches
    common = dict(actor=supervisor, case_id=mixed.pk, batch_id=row.pk)
    change = dict(
        **common,
        token=row.correct_token,
        carrier="Example courier B",
        reason="Corrected details.",
        returned_on=row.current.returned_on,
    )
    void = dict(**common, token=row.void_token, reason="Mistaken dispatch.")
    for bad in (
        {"token": row.void_token},
        {"reason": ""},
        {"reason": "x" * 1001},
        {"carrier": row.current.carrier},
        {"returned_on": row.current.returned_on - timedelta(days=2)},
        {"returned_on": row.current.returned_on + timedelta(days=2)},
    ):
        with pytest.raises(ValidationError):
            returns.correct(**(change | bad))
    for bad in ({"token": row.correct_token}, {"reason": ""}, {"reason": " " * 10}):
        with pytest.raises(ValidationError):
            returns.void(**(void | bad))
    returns.correct(**change)
    with pytest.raises(ValidationError, match="changed"):
        returns.correct(**(change | {"reason": "Different decision."}))
    with pytest.raises(ValidationError, match="changed"):
        returns.void(**void)
    [updated] = selectors.options(supervisor, mixed.pk).batches
    returns.void(**(void | {"token": updated.void_token}))
    commit_checks()
    with pytest.raises(ValidationError, match="changed"):
        returns.correct(**(change | {"token": updated.correct_token}))
    with pytest.raises(IntegrityError), transaction.atomic():
        entry(saved, supervisor, sequence=4, action="corrected", carrier="Other", reason="Later.")
    for model in (ReturnBatch, ReturnLine, ReturnRevision):
        table = connection.ops.quote_name(model._meta.db_table)
        for sql in (f"UPDATE {table} SET id = id", f"DELETE FROM {table}"):
            with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql)
    with (
        pytest.raises(DatabaseError, match="must be retained"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(import_module("consultations.migrations.0004_returns").REVERSE)
    assert ReturnRevision.objects.count() == 3 and selectors.owed(supervisor, mixed.pk).count() == 3
