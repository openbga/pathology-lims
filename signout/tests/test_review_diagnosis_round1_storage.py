"""PostgreSQL checks for diagnosis history, link lifetimes and migration over an assigned case."""

from contextlib import contextmanager, nullcontext
from datetime import timedelta

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from cases.models import MAX_PARTS, Case, Part, designator_for
from core.models import AccessKind, AccessRecord, AuditEvent
from further_work.status import FURTHER_WORK
from histology.tests.helpers import accession_case
from patients.models import Patient
from signout import diagnosis
from signout.models import Assignment, Diagnosis, DiagnosisPart, DiagnosisRevision
from signout.services import assign_case
from signout.tests.conftest import *  # noqa: F403 - synthetic fixtures and their dependencies
from signout.tests.diagnosis_helpers import columns_before_0005
from signout.tests.test_review_round1_upgrade import historical_case_stages

pytestmark = pytest.mark.django_db(transaction=True)

ASSIGNMENT = "0002_assignment_database_rules"
TABLES = "0003_diagnosis"
RULES = "0004_diagnosis_database_rules"
CONSISTENCY = "0005_diagnosis_revision_rules"


def records(*models):
    return {model: list(model.objects.order_by("pk").values()) for model in models}


def save(actor, case, parts, text, *, last=None, microscopic="", comment=""):
    return diagnosis.save_diagnosis(
        actor=actor,
        case_id=case.pk,
        parts=parts,
        text=text,
        microscopic=microscopic,
        comment=comment,
        diagnosis_id=last.pk if last else None,
        expected_revision=last.revision if last else None,
    )


def remove(actor, case, last):
    return diagnosis.remove_diagnosis(
        actor=actor, case_id=case.pk, diagnosis_id=last.pk, expected_revision=last.revision
    )


@pytest.fixture
def assigned(case, pathologist, supervisor):
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None)
    return case


def test_handover_and_reuse_preserve_each_saved_state_and_link_lifetime(
    assigned, parts, supervisor, pathologist, pathologist_two
):
    a, b = parts
    first = save(pathologist, assigned, [b, a], "First wording", microscopic="M1", comment="C1")
    second = save(pathologist, assigned, [b], "Second wording", last=first, comment="C2")
    current = Assignment.objects.get(case=assigned)
    assign_case(
        actor=supervisor,
        case_id=assigned.pk,
        pathologist=pathologist_two,
        seen=current.pk,
        reason="Scheduled handover",
    )
    sibling = save(pathologist_two, assigned, [a], "Another draft")
    remove(pathologist_two, assigned, sibling)
    third = save(pathologist_two, assigned, [a, b], "Third wording", last=second, microscopic="M3")
    last = remove(pathologist_two, assigned, third)
    replacement = save(pathologist_two, assigned, [b], "Replacement wording")

    history = list(first.revisions.order_by("number"))
    expected = [
        (1, "A, B", "First wording", "M1", "C1", pathologist.pk, False, first.updated_at),
        (2, "B", "Second wording", "", "C2", pathologist.pk, False, second.updated_at),
        (3, "A, B", "Third wording", "M3", "", pathologist_two.pk, False, third.updated_at),
        (4, "A, B", "Third wording", "M3", "", pathologist_two.pk, True, last.updated_at),
    ]
    assert [
        (h.number, h.parts, h.text, h.microscopic, h.comment, h.saved_by_id, h.removed, h.saved_at)
        for h in history
    ] == expected
    assert last.created_by_id == pathologist.pk
    assert last.removed_by_id == pathologist_two.pk
    assert last.removed_at == last.updated_at
    assert list(
        first.links.order_by("part_id", "pk").values_list("part_id", "linked_at", "released_at")
    ) == [
        (a.pk, first.updated_at, second.updated_at),
        (a.pk, third.updated_at, last.updated_at),
        (b.pk, first.updated_at, last.updated_at),
    ]
    assert list(
        DiagnosisPart.objects.filter(part__case=assigned, released_at__isnull=True).values_list(
            "diagnosis_id", "part_id"
        )
    ) == [(replacement.pk, b.pk)]
    events = sorted(
        AuditEvent.objects.filter(object_type="signout.diagnosis", object_id=str(first.pk)),
        key=lambda event: event.after["revision"],
    )
    assert [e.actor_id for e in events] == [entry[5] for entry in expected]
    assert [e.before for e in events] == [{}, *(e.after for e in events[:-1])]
    assert [
        (e.after["parts"], e.after["diagnosis"], e.after["microscopic"], e.after["comment"])
        for e in events
    ] == [entry[1:5] for entry in expected]


@pytest.mark.parametrize("operation", ["add", "change", "remove"])
def test_audit_failure_rolls_back_draft_snapshot_and_all_links(
    assigned, parts, pathologist, monkeypatch, operation
):
    a, b = parts
    old = save(pathologist, assigned, [a], "Stored wording")
    models = (Diagnosis, DiagnosisPart, DiagnosisRevision, AuditEvent)
    before = records(*models)
    record = diagnosis.record_event

    def fail_after_recording(**kwargs):
        record(**kwargs)
        raise RuntimeError("Synthetic transaction interruption")

    monkeypatch.setattr(diagnosis, "record_event", fail_after_recording)
    with pytest.raises(RuntimeError, match="Synthetic transaction interruption"):
        if operation == "remove":
            remove(pathologist, assigned, old)
        elif operation == "change":
            save(pathologist, assigned, [b], "Changed wording", last=old)
        else:
            save(pathologist, assigned, [b], "New wording")
    assert records(*models) == before


def test_revision_covers_the_whole_supported_case(
    accessioner, accession_args, pathologist, supervisor
):
    args = accession_args()
    args["parts"] = [dict(args["parts"][0]) for _ in range(MAX_PARTS)]
    case = accession_case(actor=accessioner, **args)
    assign_case(actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None)
    ids = list(case.parts.order_by("sequence").values_list("pk", flat=True))
    expected = ", ".join(designator_for(n) for n in range(1, MAX_PARTS + 1))
    draft = save(pathologist, case, reversed(ids), "One synthetic finding across all parts")
    assert draft.revisions.get().parts == expected
    assert draft.links.filter(released_at__isnull=True).count() == MAX_PARTS
    removed = remove(pathologist, case, draft)
    assert removed.revisions.get(number=2).parts == expected
    assert not removed.links.filter(released_at__isnull=True).exists()


def migrate(target):
    MigrationExecutor(connection).migrate([("signout", target)])


@contextmanager
def at_migration(target):
    # Every app's latest: a later app's migration that depends on signout's (reports 0003) is
    # unapplied with it, and applied again here.
    original = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        migrate(target)
        yield
    finally:
        MigrationExecutor(connection).migrate(original)


def test_populated_0002_assignments_survive_upgrade_empty_rollback_and_reinstall(
    accessioner, accession_args, supervisor, pathologist, pathologist_two
):
    diagnosis_tables = {m._meta.db_table for m in (Diagnosis, DiagnosisRevision, DiagnosisPart)}
    models = (Case, Part, Patient, Assignment, AuditEvent, AccessRecord)
    with at_migration(ASSIGNMENT), historical_case_stages(FURTHER_WORK):
        assert diagnosis_tables.isdisjoint(connection.introspection.table_names())
        case = accession_case(actor=accessioner, **accession_args())
        assigned = assign_case(
            actor=supervisor, case_id=case.pk, pathologist=pathologist, seen=None
        )
        assign_case(
            actor=supervisor,
            case_id=case.pk,
            pathologist=pathologist_two,
            seen=assigned.pk,
            reason="Synthetic handover before upgrade",
        )
        AccessRecord.objects.create(
            account=supervisor,
            capacity="laboratory",
            kind=AccessKind.RECORD,
            object_type="cases.case",
            object_id=str(case.pk),
        )
        before = records(*models)
        # The save is the current service's: on the schema it is written for (0005's columns).
        for target in (TABLES, RULES, TABLES, ASSIGNMENT, RULES, CONSISTENCY):
            migrate(target)
            assert records(*models) == before
            tables = set(connection.introspection.table_names())
            if target == ASSIGNMENT:
                assert diagnosis_tables.isdisjoint(tables)
            else:
                assert diagnosis_tables <= tables
                assert all(
                    not m.objects.exists() for m in (Diagnosis, DiagnosisRevision, DiagnosisPart)
                )
        draft = save(pathologist_two, case, [case.parts.get()], "First post-upgrade finding")
        assert draft.revisions.get().saved_by_id == pathologist_two.pk


@pytest.mark.parametrize(
    ("installed", "previous"), [(TABLES, ASSIGNMENT), (RULES, TABLES), (CONSISTENCY, RULES)]
)
@pytest.mark.parametrize("retained", ["draft", "audit", "access"])
def test_each_rollback_guard_keeps_existing_draft_or_history_alone(
    installed, previous, retained, assigned, pathologist, parts
):
    # Before 0005 its columns are not there; from 0005 a link names the change that made it, and
    # the draft's creation is its first save (one time).
    numbered = {"linked_in": 1} if installed == CONSISTENCY else {}
    with at_migration(installed), columns_before_0005() if not numbered else nullcontext():
        if retained == "draft":
            # A complete draft, its part and revision without an AuditEvent isolates the row guard.
            with transaction.atomic():
                when = timezone.now()
                row = Diagnosis.objects.create(
                    case=assigned,
                    text="Original",
                    created_by=pathologist,
                    created_at=when,
                    updated_by=pathologist,
                    updated_at=when,
                )
                DiagnosisPart.objects.create(
                    diagnosis=row, part=parts[0], linked_at=row.updated_at, **numbered
                )
                DiagnosisRevision.objects.create(
                    diagnosis=row,
                    number=1,
                    text=row.text,
                    parts=parts[0].designator,
                    saved_by=pathologist,
                    saved_at=row.updated_at,
                )
        elif retained == "audit":
            AuditEvent.objects.create(
                actor=pathologist,
                action="diagnosis.drafted",
                object_type="signout.diagnosis",
                object_id="73",
            )
        else:
            AccessRecord.objects.create(
                account=pathologist,
                capacity="laboratory",
                kind=AccessKind.HISTORY,
                object_type="signout.diagnosis",
                object_id="73",
            )
        models = (Assignment, Diagnosis, DiagnosisPart, DiagnosisRevision, AuditEvent, AccessRecord)
        before = records(*models)
        with pytest.raises(DatabaseError, match=f"Refusing to unapply signout.{installed[:4]}"):
            migrate(previous)
        assert ("signout", installed) in MigrationExecutor(connection).loader.applied_migrations
        assert records(*models) == before


@pytest.mark.parametrize(
    "incomplete",
    ["no_snapshot", "gap", "future_snapshot", "wrong_text", "wrong_parts", "removed_still_linked"],
)
def test_incomplete_changes_cannot_commit_as_a_saved_revision(
    assigned, pathologist, parts, incomplete
):
    """An ordinary model transaction either records the whole draft save or fails to commit."""
    first = save(pathologist, assigned, [parts[0]], "Original")
    before = records(Diagnosis, DiagnosisRevision, DiagnosisPart)
    when = first.updated_at + timedelta(seconds=1)
    removed = incomplete == "removed_still_linked"
    number = 3 if incomplete == "gap" else 2
    with pytest.raises(IntegrityError), transaction.atomic():
        if incomplete != "future_snapshot":
            Diagnosis.objects.filter(pk=first.pk).update(
                text="Revised",
                updated_at=when,
                revision=number,
                removed_at=when if removed else None,
                removed_by=pathologist if removed else None,
            )
        if incomplete != "no_snapshot":
            DiagnosisRevision.objects.create(
                diagnosis=first,
                number=number,
                text="Unrelated words" if incomplete == "wrong_text" else "Revised",
                parts="B" if incomplete == "wrong_parts" else "A",
                saved_by=pathologist,
                saved_at=when,
                removed=removed,
            )
    assert records(Diagnosis, DiagnosisRevision, DiagnosisPart) == before


def test_matching_latest_revision_cannot_hide_a_mismatched_intermediate_save(
    assigned, pathologist, parts
):
    first = save(pathologist, assigned, [parts[0]], "Original")
    before = records(Diagnosis, DiagnosisRevision, DiagnosisPart)
    with pytest.raises(IntegrityError), transaction.atomic():
        for number, text, snapshot in [(2, "Second", "Unrelated words"), (3, "Third", "Third")]:
            when = first.updated_at + timedelta(seconds=number)
            Diagnosis.objects.filter(pk=first.pk).update(
                text=text, updated_at=when, revision=number
            )
            DiagnosisRevision.objects.create(
                diagnosis=first,
                number=number,
                text=snapshot,
                parts="A",
                saved_at=when,
                saved_by=pathologist,
            )
    assert records(Diagnosis, DiagnosisRevision, DiagnosisPart) == before
