"""Direct database invariants and upgrades over ordinary, unlinked handovers."""

from datetime import timedelta
from importlib import import_module
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from cases.days import laboratory_date, laboratory_zone
from consultations.models import ReturnLine
from custody import events
from custody.models import Action, CustodyEvent
from custody.tests.helpers import edit, location, move, scope
from further_work import services as orders
from further_work.tests.test_domain import placement
from referrals import dispatch, returns
from referrals import dispatch_evidence as evidence
from referrals import dispatch_selectors as read
from referrals.models import Dispatch, DispatchLine, DispatchRevision, ReturnAttempt
from signout.tests.test_review_round1_upgrade import historical_case_stages
from stations.tests.conftest import *  # noqa: F403

from .test_dispatch import immediate, scanning, sending
from .test_dispatch import inside as inside
from .test_dispatch import outside as outside

pytestmark = pytest.mark.django_db


def _new(case, outside, **changes):
    return Dispatch.objects.create(
        **(dict(case=case, laboratory_revision=outside, sequence=1, item_count=1) | changes)
    )


def _entry(request, actor, **changes):
    return DispatchRevision.objects.create(
        **(
            dict(
                dispatch=request,
                sequence=1,
                action="sent",
                test="Example",
                carrier="Example",
                tracking_number="0123",
                sent_on=laboratory_date(timezone.now()),
                time_zone=laboratory_zone().key,
                actor=actor,
                patient_id=request.case.patient_id,
                submission_id=uuid4(),
            )
            | changes
        )
    )


def _sent(actor, case, item, destination_id):
    facts = scope(case, item)
    return events.append(
        actor=actor,
        **facts,
        seen=events.position(**facts),
        action=Action.SENT,
        destination_id=destination_id,
        handler_id=actor.pk,
        relinquished_by_id=actor.pk,
        submission_id=uuid4(),
    )


def _returned(actor, case, item, destination_id):
    facts = scope(case, item)
    return events.append(
        actor=actor,
        **facts,
        seen=events.position(**facts),
        action=Action.RETURNED,
        destination_id=destination_id,
        handler_id=actor.pk,
        received_by_id=actor.pk,
        submission_id=uuid4(),
    )


def test_append_only_and_guarded_rollback(case, material, supervisor, outside, inside):
    request = dispatch.send(**sending(supervisor, case, outside, material.slide))
    returns.scan(**scanning(supervisor, request, inside))
    immediate()
    for model in (Dispatch, DispatchRevision, DispatchLine, ReturnAttempt):
        table = connection.ops.quote_name(model._meta.db_table)
        for sql in (f"UPDATE {table} SET id = id", f"DELETE FROM {table}"):
            with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql)
    migration = import_module("referrals.migrations.0002_dispatch")
    with (
        pytest.raises(DatabaseError, match="must be retained"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(migration.REVERSE)
    assert Dispatch.objects.get() == request and ReturnAttempt.objects.count() == 1


def test_required_roster_current_directory_role_and_time(
    case,
    supervisor,
    outside,
    billing,
):
    with pytest.raises(IntegrityError, match="entire roster"), transaction.atomic():
        _new(case, outside)
        immediate()
    with pytest.raises(IntegrityError, match="sequence"), transaction.atomic():
        _new(case, outside, sequence=2)
    for changes in (
        {"actor": billing},
        {"sequence": 2},
        {"patient_id": case.patient_id + 1000},
        {"target_id": 101},
        {"test": "  "},
        {"carrier": ""},
        {"reason": "Unexpected"},
        {"sent_on": laboratory_date(case.received_at) - timedelta(days=2)},
        {"sent_on": laboratory_date(timezone.now()) + timedelta(days=2)},
        {"recorded_at": timezone.now() - timedelta(days=1)},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            _entry(_new(case, outside), **({"actor": supervisor} | changes))
    edit(supervisor, outside.location_revision.location, name="Changed place")
    with pytest.raises(IntegrityError, match="active referral"), transaction.atomic():
        _new(case, outside)
    assert not Dispatch.objects.exists()


def test_every_line_requires_its_own_exact_new_send(
    case,
    material,
    supervisor,
    assistant,
    outside,
    another_case,
):
    wrong_place = location(supervisor, "DIFFERENT", "external").revisions.get()
    prior = move(supervisor, case, material.uncut, outside.location_revision.location)
    for change in ("prior", "actor", "place", "part", "item", "kind"):
        with pytest.raises(IntegrityError, match="available item"), transaction.atomic():
            request = _new(case, outside)
            _entry(request, supervisor)
            sent = (
                prior
                if change == "prior"
                else _sent(
                    assistant if change == "actor" else supervisor,
                    case,
                    material.block,
                    wrong_place.pk if change == "place" else outside.location_revision_id,
                )
            )
            DispatchLine.objects.create(
                dispatch=request,
                sent=sent,
                part=another_case.parts.first() if change == "part" else material.part,
                kind="slide" if change == "kind" else "block",
                item_id=material.uncut.pk if change in ("item", "prior") else material.block.pk,
            )
    assert CustodyEvent.objects.get() == prior and not Dispatch.objects.exists()


def test_sql_checks_active_work_and_ancestry(slide_case, signer):
    case, slide = slide_case
    with connection.cursor() as cursor:

        def allowed(kind, item_id, part=slide.part_id):
            cursor.execute(
                "SELECT referrals_available(%s, %s, %s, %s)", [case.pk, part, kind, item_id]
            )
            return cursor.fetchone()[0]

        assert allowed("block", slide.block_id) and allowed("slide", slide.pk)
        assert not allowed("block", slide.block_id, slide.part_id + 1000)
        orders.place(**placement(case, slide, signer))
        assert not allowed("block", slide.block_id) and allowed("slide", slide.pk)


def test_no_unpaired_return_void_or_misleading_mismatch(
    case,
    material,
    supervisor,
    outside,
    inside,
    billing,
):
    request = dispatch.send(**sending(supervisor, case, outside, material.direct))
    line = request.lines.get()
    prior = request.revisions.get()
    immediate()
    with pytest.raises(IntegrityError, match="matching return"), transaction.atomic():
        _returned(supervisor, case, material.direct, inside.pk)
        immediate()
    with pytest.raises(IntegrityError, match="matching return"), transaction.atomic():
        facts = scope(case, material.direct)
        events.append(
            actor=supervisor,
            **facts,
            seen=events.position(**facts),
            action=Action.CORRECTED,
            destination_id=None,
            handler_id=supervisor.pk,
            reason="Not paired.",
            submission_id=uuid4(),
        )
        immediate()
    with pytest.raises(IntegrityError, match="every affected"), transaction.atomic():
        _entry(
            request,
            supervisor,
            sequence=2,
            action="voided",
            reason="No corrections.",
            **{name: getattr(prior, name) for name in dispatch.DETAILS},
        )
        immediate()
    for change in (
        {"actor": billing},
        {"patient_id": case.patient_id + 1},
        {"returned": line.sent},
        {"review_digest": ""},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            ReturnAttempt.objects.create(
                **(
                    dict(
                        line=line,
                        outcome="mismatch",
                        actor=supervisor,
                        patient_id=case.patient_id,
                        submission_id=uuid4(),
                        review_digest="f" * 64,
                    )
                    | change
                )
            )
    assert read.outstanding().get() == line and CustodyEvent.objects.get() == line.sent


def test_exact_scan_evidence_and_audit_are_required_together(
    case,
    material,
    supervisor,
    assistant,
    outside,
    inside,
):
    request = dispatch.send(**sending(supervisor, case, outside, material.direct, material.block))
    direct, block = request.lines.order_by("pk")
    immediate()
    for change in ("line", "actor", "scan", "submission", "no audit"):
        error = "audit event" if change == "no audit" else "exact identifier"
        with pytest.raises(IntegrityError, match=error), transaction.atomic():
            event = _returned(supervisor, case, material.direct, inside.pk)
            line = block if change == "line" else direct
            receiver = assistant if change == "actor" else supervisor
            identifier = f"{case.number}-A-1" + (" " if change == "scan" else "")
            submission = uuid4() if change == "submission" else event.submission_id
            ReturnAttempt.objects.create(
                line=line,
                returned=event,
                outcome="matched",
                actor=receiver,
                patient_id=case.patient_id,
                submission_id=submission,
                review_digest=evidence.review_digest(
                    receiver, submission, line.pk, inside.pk, identifier
                ),
            )
            immediate()
    assert read.outstanding().count() == 2 and not ReturnAttempt.objects.exists()
    with connection.cursor() as cursor:
        cursor.execute("SELECT id FROM referrals_outstanding ORDER BY id")
        assert cursor.fetchall() == [(direct.pk,), (block.pk,)]


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_manual_transfer_without_claiming_it(
    case,
    material,
    supervisor,
    inside,
    outside,
):
    executor = MigrationExecutor(connection)
    original = executor.loader.graph.leaf_nodes()
    try:
        previous = executor.migrate([("referrals", "0001_initial")])
        tables = connection.introspection.table_names()
        assert DispatchLine._meta.db_table not in tables
        assert ReturnLine._meta.db_table not in tables
        # This manual handover predates both referral and consultation links.
        with (
            historical_case_stages(),
            patch.object(DispatchLine, "objects", DispatchLine.objects.none()),
        ):
            old = move(supervisor, case, material.block, outside.location_revision.location)
        assert old.action == Action.SENT and old.destination_id == outside.location_revision_id
        historical_event = previous.apps.get_model("custody", "CustodyEvent")
        before = list(historical_event.objects.values())
    finally:
        MigrationExecutor(connection).migrate(original)
    assert list(CustodyEvent.objects.values()) == before and not read.outstanding().exists()
    assert not DispatchLine.objects.exists()
    receipt = move(supervisor, case, material.block, inside.location)
    assert receipt.action == Action.RETURNED
    assert receipt.previous_id == old.pk and not ReturnAttempt.objects.exists()
    current = dispatch.send(**sending(supervisor, case, outside, material.block))
    assert current.lines.get().sent.previous_id == receipt.pk
