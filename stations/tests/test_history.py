"""Attribution and append-only constraints hold even below the station services."""

from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.views.debug import SafeExceptionReporterFilter

from core.models import AuditEvent
from stations import services
from stations.models import Inventory, Scan
from stations.selectors import lookup_token
from stations.services import lookup, verify
from stations.tests.helpers import scan, scan_args, start, target

pytestmark = pytest.mark.django_db


def test_storage_rejects_rewrites_deletes_and_duplicate_matches(case, material, supervisor):
    start(supervisor, case)
    scan(supervisor, target(case, "assembly"), f"{case.number}-A-1")
    for model in (Inventory, Scan):
        with pytest.raises(DatabaseError), transaction.atomic():
            model.objects.update(submission_id=uuid4())
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {model._meta.db_table}")
    stored = Scan.objects.values().get()
    del stored["id"]
    for change in [
        {},
        {"scanned_id": material.aside.pk},
        {"scanned_kind": "block"},
        {"scanned_case_id": None},
        {"scanned_case_id": case.pk + 1000},
        {"inventory_id": None},
        {"material": "c" * 64},
        {"scanned_id": material.slide.pk, "outcome": "already"},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            Scan.objects.create(**(stored | change | {"submission_id": uuid4()}))
    assert Scan.objects.count() == 1


def test_an_inventory_requires_distinct_slides_of_its_case(
    case, material, supervisor, another_case
):
    start(supervisor, case)
    stored = Inventory.objects.values().get()
    del stored["id"]
    for change in [
        {"slide_ids": []},
        {"slide_ids": [material.slide.pk, material.slide.pk]},
        {"slide_ids": [material.aside.pk]},
        {"case_id": another_case.pk},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            Inventory.objects.create(**(stored | change | {"submission_id": uuid4()}))
    assert Inventory.objects.count() == 1


def test_database_checks_source_and_child_relationships(
    case, material, histotechnologist, supervisor, another_case
):
    scope = target(case, "microtomy", material.part)
    source = scan(supervisor, scope, material.part.label)
    scan(supervisor, scope, f"{case.number}-A-1", source.confirmed)
    row = Scan.objects.values().get(confirmed_id=source.confirmed)
    del row["id"]
    for change in [
        {"scanned_id": material.slide.pk},
        {"source_id": another_case.parts.get().pk},
        {"actor_id": histotechnologist.pk},
        {"confirmed_id": None},
        {"material": "c" * 64},
    ]:
        with pytest.raises(IntegrityError), transaction.atomic():
            Scan.objects.create(**(row | change | {"submission_id": uuid4()}))
    assert Scan.objects.count() == 2


def test_audit_failure_rolls_back_every_kind_of_submission(case, material, supervisor, monkeypatch):
    original = services.record_event

    def fail_after_insert(**kwargs):
        original(**kwargs)
        raise ValidationError("Could not save this event.")

    monkeypatch.setattr(services, "record_event", fail_after_insert)
    with pytest.raises(ValidationError, match="Could not save"):
        start(supervisor, case)
    with pytest.raises(ValidationError, match="Could not save"):
        scan(supervisor, target(case, "grossing", material.part), material.part.label)
    with pytest.raises(ValidationError, match="Could not save"):
        lookup(actor=supervisor, token=lookup_token(supervisor), identifier="Unknown item")
    assert not Inventory.objects.exists() and not Scan.objects.exists()
    assert not AuditEvent.objects.filter(object_type__startswith="stations.").exists()


def test_unknown_identifiers_redacted_in_tracebacks(
    case, parts, plain_assistant, monkeypatch, settings
):
    settings.DEBUG = False
    submitted = "ZZ-private-text"

    def fail(**kwargs):
        raise BufferError("Synthetic failure.")

    monkeypatch.setattr(services, "record_event", fail)
    args = scan_args(plain_assistant, target(case, "grossing", parts[0]), submitted)
    with pytest.raises(BufferError) as failure:
        verify(**args)
    reporter = SafeExceptionReporterFilter()
    for entry in failure.traceback:
        if entry.frame.code.name == "verify":
            variables = dict(reporter.get_traceback_frame_variables(None, entry.frame.raw))
            assert variables["identifier"] == reporter.cleansed_substitute
            break
    else:
        pytest.fail("No station verification frame")
    assert not Scan.objects.exists()
