"""Immutable handling, attributable observations and coexistence with pre-custody scans."""

import uuid
from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from core.models import AuditEvent
from custody import events
from custody.models import CustodyEvent
from custody.selectors import history
from custody.tests.helpers import edit, location, move, scope
from stations import services
from stations.models import Scan
from stations.selectors import lookup_token
from stations.services import lookup
from stations.tests.helpers import scan, target

pytestmark = pytest.mark.django_db


def _copy(event):
    row = CustodyEvent.objects.values().get(pk=event.pk)
    del row["id"]
    if row["submission_id"]:
        row["submission_id"] = uuid.uuid4()
    return row


def test_no_rewrite_forks_cross_item_endpoints_or_backdating(
    case, material, another_case, supervisor, assistant
):
    bench = location(supervisor)
    office = location(supervisor, "OFFICE", "office")
    root = move(supervisor, case, material.part, bench)
    moved = move(supervisor, case, material.part, office)
    foreign = move(assistant, another_case, another_case.parts.first(), bench)
    with pytest.raises(DatabaseError), transaction.atomic():
        CustodyEvent.objects.filter(pk=root.pk).update(actor=assistant)
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM custody_custodyevent")
    with pytest.raises(IntegrityError), transaction.atomic():
        CustodyEvent.objects.create(**_copy(root))
    with pytest.raises(IntegrityError), transaction.atomic():
        CustodyEvent.objects.create(**_copy(moved))
    row = _copy(moved) | {
        "previous_id": moved.pk,
        "source_id": moved.destination_id,
        "destination_id": root.destination_id,
    }
    past = moved.occurred_at - timedelta(days=1)
    future = moved.occurred_at + timedelta(days=1)
    for change in [
        dict(previous_id=foreign.pk),
        dict(previous_id=None),
        dict(source_id=root.destination_id),
        dict(destination_id=None),
        dict(kind="case"),
        dict(case_id=another_case.pk),
        dict(item_id=material.part.pk + 10000),
        dict(handler_id=assistant.pk),
        dict(actor_id=assistant.pk),
        dict(received_by_id=assistant.pk),
        dict(relinquished_by_id=assistant.pk),
        dict(occurred_at=past, handled_at=past),
        dict(occurred_at=future, handled_at=future),
        dict(action="corrected"),
        dict(action="observed"),
        dict(submission_id=None),
        dict(reason="Unexpected"),
        dict(id=-1),
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            CustodyEvent.objects.create(**(row | change))
    # Equal server times are ordered by the one successor, even if the clock cannot advance.
    last = CustodyEvent.objects.create(**row)
    assert last.occurred_at == moved.occurred_at and last.pk > moved.pk
    assert history(supervisor, **scope(case, material.part)).row.location == bench


def test_scan_evidence_cannot_be_reused_or_promoted(case, material, supervisor, assistant):
    place = location(supervisor)
    prior = move(supervisor, case, material.part, place)
    lookup(actor=assistant, token=lookup_token(assistant), identifier=material.part.label)
    observed = CustodyEvent.objects.get(scan__isnull=False)
    with pytest.raises(IntegrityError), transaction.atomic():
        CustodyEvent.objects.create(**_copy(observed))
    second = Scan.objects.create(
        actor=assistant,
        station="lookup",
        submission_id=uuid.uuid4(),
        case_id=case.pk,
        scanned_case_id=case.pk,
        scanned_id=material.part.pk,
        scanned_kind="part",
        outcome="found",
    )
    row = _copy(observed) | dict(scan_id=second.pk, occurred_at=second.scanned_at)
    for change in [
        dict(action="verified", handler_id=assistant.pk, handled_at=second.scanned_at),
        dict(actor_id=supervisor.pk),
        dict(previous_id=observed.pk),
        dict(source_id=None),
        dict(destination_id=None),
        dict(occurred_at=observed.occurred_at),
        dict(proposed_location_id=place.pk),
        dict(item_id=case.parts.last().pk),
        dict(reason="No"),
        dict(previous_id=None, source_id=prior.destination_id),
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            CustodyEvent.objects.create(**(row | change))


def test_every_audit_failure_rolls_back_the_whole_change(case, material, supervisor, monkeypatch):
    place = location(supervisor)
    original = events.record_event

    def fail(**kwargs):
        original(**kwargs)
        raise ValidationError("Synthetic audit failure.")

    with monkeypatch.context() as scope:
        scope.setattr(events, "record_event", fail)
        with pytest.raises(ValidationError, match="audit failure"):
            move(supervisor, case, material.slide, place)
        with pytest.raises(ValidationError, match="audit failure"):
            scan(supervisor, target(case, "grossing", material.part), material.part.label)
    monkeypatch.setattr(services, "record_event", fail)
    with pytest.raises(ValidationError, match="audit failure"):
        lookup(actor=supervisor, token=lookup_token(supervisor), identifier=material.part.label)
    assert not CustodyEvent.objects.exists() and not Scan.objects.exists()
    assert not AuditEvent.objects.filter(action__in=(events.RECORDED, services.SCANNED)).exists()


@pytest.mark.django_db(transaction=True)
def test_upgrade_preserves_scans_without_inventing_prior_custody(case, material, supervisor):
    executor = MigrationExecutor(connection)
    original = executor.loader.graph.leaf_nodes()
    try:
        state = executor.migrate([("custody", None), ("stations", "0001_initial")])
        old = state.apps.get_model("stations", "Scan")
        earlier = old.objects.create(
            actor_id=supervisor.pk,
            station="lookup",
            submission_id=uuid.uuid4(),
            case_id=case.pk,
            scanned_case_id=case.pk,
            scanned_kind="part",
            scanned_id=material.part.pk,
            outcome="found",
        )
    finally:
        MigrationExecutor(connection).migrate(original)
    assert not CustodyEvent.objects.exists() and Scan.objects.get().pk == earlier.pk
    page = history(supervisor, **scope(case, material.part))
    assert page.row.location is None and page.row.handler == ""
    (prior,) = page.events
    assert prior.legacy and not prior.pk and not prior.recorded_at
    assert prior.actor == supervisor.username and prior.occurred_at == earlier.scanned_at
    assert not prior.source and not prior.destination
    scan(supervisor, target(case, "grossing", material.part), material.part.label)
    current = history(supervisor, **scope(case, material.part))
    assert current.events[0] == prior and not current.events[1].legacy
    assert current.row.handler == supervisor.username and current.row.location is None
    assert CustodyEvent.objects.get().previous_id is None


def test_only_the_current_retired_revision_can_be_kept_for_a_handler_correction(
    case, material, supervisor, assistant
):
    item = material.block
    shelf = location(supervisor)
    previous = move(supervisor, case, item, shelf)
    retired = edit(supervisor, shelf, is_active=False)
    other = edit(supervisor, location(supervisor, "OTHER"), is_active=False)
    revision = retired.revisions.get(revision=2)
    row = _copy(previous) | dict(
        previous_id=previous.pk,
        source_id=revision.pk,
        destination_id=revision.pk,
        action="corrected",
        reason="Wrong handler.",
        handler_id=assistant.pk,
        handler_specified=True,
    )
    for change in (
        dict(destination_id=other.revisions.get(revision=2).pk),
        dict(source_id=previous.destination_id),
        dict(handler_id=previous.handler_id),
        dict(handler_specified=False),
        dict(reason=""),
        dict(
            action="handed",
            reason="",
            handler_specified=False,
            relinquished_by_id=supervisor.pk,
            received_by_id=assistant.pk,
        ),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            CustodyEvent.objects.create(**(row | change))
    edit(supervisor, retired, name="Retired shelf")
    with pytest.raises(IntegrityError, match="active destination"), transaction.atomic():
        CustodyEvent.objects.create(**row)
    assert CustodyEvent.objects.get() == previous
