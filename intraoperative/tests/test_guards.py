"""Exercise database history and release evidence without the application writers."""

from datetime import timedelta
from importlib import import_module

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from accounts.roles import SIGN_OUT_CAPABILITY
from core.models import AuditEvent
from intraoperative import services
from intraoperative.models import Correlation, Entry, Kind, Material, Outcome, Receipt, Result
from intraoperative.tests.factories import conversation, correlation, receipt, result
from intraoperative.tests.test_domain import REASON, ready
from intraoperative.tests.test_material import links
from reports.tests.test_database import run
from signout.models import DiagnosisRevision

pytestmark = pytest.mark.django_db


def revision(previous, **changes):
    fields = {
        field.attname: getattr(previous, field.attname)
        for field in previous._meta.fields
        if not field.primary_key and field.name != "recorded_at"
    }
    return (
        fields
        | {
            "supersedes_id": previous.pk,
            "revision": previous.revision + 1,
            "reason": REASON,
        }
        | changes
    )


def compare(model, valid, *refusals):
    """Prove the base facts are accepted, then vary just one fact at a time."""
    with transaction.atomic():
        model.objects.create(**valid)
        transaction.set_rollback(True)
    for delta in refusals:
        with pytest.raises(IntegrityError) as failure, transaction.atomic():
            model.objects.create(**(valid | delta))
        assert failure.value.__cause__.sqlstate in ("23505", "23514")


def test_each_table_is_append_only_and_cannot_be_uninstalled_with_evidence(slide_case, signer):
    case, slide = slide_case
    saved = receipt(signer, case, kind=Kind.FROZEN)
    correlated = correlation(signer, result(signer, saved, **links(slide)))
    for model in (Entry, Receipt, Result, Material, Correlation):
        table = model._meta.db_table
        for statement in (f"UPDATE {table} SET id = id", f"DELETE FROM {table}"):
            with pytest.raises(DatabaseError, match="Historical records"), transaction.atomic():
                run(statement)
    assert Correlation.objects.get() == correlated
    with pytest.raises(DatabaseError, match="Refusing to remove"), transaction.atomic():
        run(import_module("intraoperative.migrations.0002_guards").DROP)


def test_direct_entry_receipt_route_actor_and_chronology(
    drafted, another_case, signer, supervisor, billing, clinic_site, other_clinic
):
    initial = receipt(signer, drafted)
    compare(
        Entry,
        {"case": drafted, "part": initial.entry.part, "number": 2},
        {"number": 1},
        {"number": 3},
        {"part": another_case.parts.first()},
    )
    compare(
        Receipt,
        revision(initial, received_at=initial.received_at + timedelta(seconds=1)),
        {"recorded_by_id": billing.pk, "recorded_by_name": billing.username},
        {"received_by_id": supervisor.pk},
        {"recorded_by_name": billing.username},
        {"assignment_id": None},
        {"client_id": other_clinic.pk},
        {"site_id": clinic_site.pk},
        {"boundary_id": 900},
        {"entry_id": 900},
        {"supersedes_id": None},
        {"revision": 3},
        {"reason": " \n"},
        {"reason": "x" * 2001},
        {"kind": "other"},
        {"voided": True},
        {"received_at": initial.received_at},
        {"received_at": initial.recorded_at + timedelta(microseconds=1)},
        {"received_at": drafted.received_at - timedelta(microseconds=1)},
        {"recorded_at": timezone.now() + timedelta(days=1)},
    )
    assert Receipt.objects.get() == initial


def test_report_and_review_original_and_successor_guards(
    drafted, another_case, signer, pathologist, supervisor, billing
):
    initial = receipt(signer, drafted)
    first = result(signer, initial)
    reviewed = correlation(signer, first)
    bad_speaker = conversation(signer, drafted, speaker_id=supervisor.pk)
    foreign = conversation(signer, another_case)
    other = receipt(signer, drafted)
    second = result(signer, other)
    compare(
        Result,
        revision(first, preliminary="Updated example."),
        {"preliminary": "   "},
        {"preliminary": "x" * 4001},
        {"reason": ""},
        {"recorded_by_id": pathologist.pk, "recorded_by_name": pathologist.username},
        {"recorded_by_id": billing.pk, "recorded_by_name": billing.username},
        {"receipt_id": other.pk},
        {"supersedes_id": second.pk},
        {"call_id": foreign.pk},
        {"call_id": bad_speaker.pk},
        {"material_count": 1},
    )
    other_draft = DiagnosisRevision.objects.get(case=drafted, parts="B")
    compare(
        Correlation,
        revision(reviewed, outcome=Outcome.MAJOR),
        {"outcome": "other"},
        {"outcome": Outcome.AGREEMENT},
        {"reason": ""},
        {"evidence": {}},
        {"evidence": reviewed.evidence | {"extra": True}},
        {"recorded_by_id": pathologist.pk, "recorded_by_name": pathologist.username},
        {"recorded_by_has_name": not reviewed.recorded_by_has_name},
        {"result_id": second.pk},
        {"receipt_id": other.pk},
        {"diagnosis_revision_id": None},
        {"diagnosis_revision_id": other_draft.pk},
        {"supersedes_id": None},
        {"revision": 4},
    )
    signer.user_permissions.remove(signer.user_permissions.get(codename=SIGN_OUT_CAPABILITY))
    with pytest.raises(IntegrityError), transaction.atomic():
        Correlation.objects.create(**revision(reviewed, outcome=Outcome.MINOR))
    assert not ready(drafted, signer)


def test_links_cannot_be_appended_later_or_committed_without_the_exact_roster(
    slide_case, signer, grossed, parts
):
    case, slide = slide_case
    saved = receipt(signer, case, kind=Kind.FROZEN)
    reported = result(signer, saved, **links(slide))
    with pytest.raises(IntegrityError, match="new result"), transaction.atomic():
        Material.objects.create(result=reported, block=slide.block)
    updated = revision(reported, preliminary="Corrected preliminary example.")
    with pytest.raises(IntegrityError, match="full block and slide"), transaction.atomic():
        Result.objects.create(**updated)
        run("SET CONSTRAINTS intraoperative_roster IMMEDIATE")
    with pytest.raises(IntegrityError, match="full block and slide"), transaction.atomic():
        unpaired = Result.objects.create(**(updated | {"material_count": 1}))
        Material.objects.create(result=unpaired, slide=slide)
        run("SET CONSTRAINTS intraoperative_roster IMMEDIATE")
    with pytest.raises(IntegrityError, match="eligible local material"), transaction.atomic():
        unpaired = Result.objects.create(**updated)
        Material.objects.create(result=unpaired, block=parts[0].blocks.first())
    assert Material.objects.count() == 2


@pytest.mark.parametrize("action", ["received", "reported", "correlated"])
def test_omitted_or_mismatched_audit_prevents_commit(drafted, signer, monkeypatch, action):
    record = services.record_event

    def mismatched(**kwargs):
        if kwargs["action"] != f"intraoperative.{action}":
            return record(**kwargs)
        if action == "reported":
            return None
        kwargs["after"]["extra"] = "Not part of the event."
        return record(**kwargs)

    monkeypatch.setattr(services, "record_event", mismatched)
    with pytest.raises(IntegrityError, match="audit together"), transaction.atomic():
        correlation(signer, result(signer, receipt(signer, drafted)))
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS intraoperative_audit IMMEDIATE")
    assert not Entry.objects.exists()
    assert not AuditEvent.objects.filter(action__startswith="intraoperative.").exists()
