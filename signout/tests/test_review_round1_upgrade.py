"""Independent PostgreSQL checks for the assignment upgrade and demonstration commands."""

from contextlib import contextmanager, nullcontext
from io import StringIO
from unittest.mock import patch

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY, has_capability
from accounts.tests.conftest import PASSWORD
from cases import corrections
from cases import seed as case_seed
from cases import status as case_status
from cases.models import Case, Part
from cases.services import accession_case
from cases.status import with_status
from catalog.models import (
    CaseKind,
    CaseType,
    Fixative,
    GynecologyAuthority,
    GynecologyChoice,
    Priority,
    Procedure,
    SexValue,
    Stain,
)
from clients.models import Client
from clinical.tests.upgrades import before_clinical_results
from consultations import material, reporting
from consultations.models import Consultation, ReceiptLine, ReturnLine
from core import demo, seeding
from core.models import AccessKind, AccessRecord, AuditEvent, Lab
from cytology import coverage, gynecology
from cytology.models import GynecologyHistory, GynecologyWorkflow, Screening, Workflow
from emergency import services as emergency
from further_work import links
from further_work.models import Order
from further_work.status import FURTHER_WORK
from histology import status as histology_status
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Grossing, Slide
from intraoperative.models import Entry
from patients.models import Patient, PatientIdentifier
from patients.services import create_patient
from referrals import guards
from referrals.models import DispatchLine
from reports import cytology as report_cytology
from reports import delivery
from reports.models import CopyRecipient, Report
from reports.stage import SIGNED_OUT
from signout.models import Assignment
from signout.selectors import unassigned_cases, worklist_cases
from signout.services import take_case
from stain_runs.tests.helpers import before_lots

pytestmark = pytest.mark.django_db(transaction=True)

FIRST = "0001_initial"
ASSIGNMENT_RULES = "0002_assignment_database_rules"
# The newest migration of the app, whichever item added it: the pages read every table it makes.
LATEST = max(
    name
    for app, name in MigrationLoader(None, ignore_no_migrations=True).graph.leaf_nodes()
    if app == "signout"
)
# core/seeding.py on main (06878bd), before the assignment feature was installed.
OLD_SEED_APPS = ("clients", "catalog", "patients", "cases", "histology")


@pytest.fixture(autouse=True)
def isolated_settings(settings, monkeypatch):
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    monkeypatch.setenv("SETUP_ADMIN_PASSWORD", PASSWORD)
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")


def command(name, **options):
    output = StringIO()
    call_command(name, stdout=output, stderr=output, verbosity=0, **options)
    return output.getvalue()


def migrate_to(target):
    # Refresh the graph's applied state after each real forward or reverse migration. LATEST is
    # every app's latest: a later app's migration that depends on signout's (reports 0003) is
    # unapplied with it, and applied again here.
    executor = MigrationExecutor(connection)
    if target == LATEST:
        executor.migrate(executor.loader.graph.leaf_nodes())
    else:
        executor.migrate([("signout", target)])


@contextmanager
def schema_at(target):
    try:
        migrate_to(target)
        yield
    finally:
        migrate_to(LATEST)


@contextmanager
def historical_case_stages(*excluded, draft_case=None):
    """Django keeps its current stage registrations in memory across schema rollback."""
    stage_tables = {FURTHER_WORK: Order._meta.db_table, SIGNED_OUT: Report._meta.db_table}
    tables = connection.introspection.table_names()
    assert not {stage_tables[code] for code in excluded}.intersection(tables)
    assert Screening._meta.db_table not in tables
    assert GynecologyWorkflow._meta.db_table not in tables
    workflow_installed = Workflow._meta.db_table in tables
    assert not workflow_installed or not Workflow.objects.exists()

    assert Consultation._meta.db_table not in tables or not Consultation.objects.exists()
    if draft_case is not None:
        assert Consultation._meta.db_table not in tables
        assert Entry._meta.db_table not in tables
        assert Case.objects.filter(pk=draft_case.pk, number=draft_case.number).exists()

    def historical_draft_route(case_id):
        assert case_id == draft_case.pk
        return False

    # Neither historical schema has a cytology or received-material case. Rebuild
    # the registered predicates with the original grossing and slide rules only.
    def no_route():
        return Q(pk__in=[])

    current = case_status.STAGES
    has_workflow = report_cytology.has_workflow
    consultation_marked = reporting.marked
    entries = Entry.objects
    gyn_hooks = (gynecology.workflow, gynecology.is_gynecologic)
    material_hooks = (material.workflow, material.in_histology, material.material_complete)
    for code in excluded:
        assert [stage.code for stage in current].count(code) == 1
    with (
        before_clinical_results(),
        patch.object(case_status, "STAGES", [s for s in current if s.code not in excluded]),
        patch.multiple(
            coverage, workflow=no_route, in_histology=no_route, ready_for_review=no_route
        ),
        patch.multiple(
            material, workflow=no_route, in_histology=no_route, material_complete=no_route
        ),
        # Bench services still use the current custody checks on a rolled-back schema.
        # Keep the real querysets for each table that is already present.
        nullcontext()
        if ReceiptLine._meta.db_table in tables
        else patch.object(ReceiptLine, "objects", ReceiptLine.objects.none()),
        nullcontext()
        if ReturnLine._meta.db_table in tables
        else patch.object(ReturnLine, "objects", ReturnLine.objects.none()),
        # Current case type changes and draft saves check for consultation entries.
        nullcontext()
        if Entry._meta.db_table in tables
        else patch.object(Entry, "objects", entries.none()),
        patch.object(gynecology, "workflow", no_route),
        patch.object(gynecology, "is_gynecologic", return_value=False),
        # Draft saves also check the route directly. Keep that lookup when its table exists.
        nullcontext()
        if workflow_installed
        else patch.object(report_cytology, "has_workflow", return_value=False),
        nullcontext()
        if draft_case is None
        else patch.object(reporting, "marked", historical_draft_route),
    ):
        histology_status.register()
        yield
    assert case_status.STAGES is current
    assert report_cytology.has_workflow is has_workflow
    assert reporting.marked is consultation_marked
    assert Entry.objects is entries
    assert (gynecology.workflow, gynecology.is_gynecologic) == gyn_hooks
    assert (material.workflow, material.in_histology, material.material_complete) == material_hooks


def setup():
    return command(
        "setup_lab",
        lab_name="Example Valley Histology Laboratory",
        admin_username="valley_keeper",
        admin_email="keeper@example.invalid",
    )


def ordinary_case():
    keeper = User.objects.get(username="valley_keeper")
    patient = create_patient(
        actor=keeper, family_name="Examplefamily", sex=SexValue.objects.get(code="F")
    )
    received = timezone.now()
    receipt = accession_case(
        actor=keeper,
        patient=patient.pk,
        case_type=CaseType.objects.get(code="SURG"),
        priority=Priority.objects.get(code="ROUTINE"),
        client=Client.objects.create(name="Example Valley Clinic", account_number="VALLEY"),
        collected_on=timezone.localdate(received),
        received_at=received,
        received_via="courier",
        parts=[
            {
                "site_text": "Left forearm",
                "procedure": Procedure.objects.get(code="PUNCH"),
                "fixative": Fixative.objects.get(code="NBF"),
            }
        ],
    )
    return Case.objects.get(pk=receipt.pk)


@contextmanager
def earlier_block_columns():
    """Use the columns before histology.0010, including on INSERT RETURNING."""
    options = Block._meta
    field = options.get_field("received")
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(cursor, options.db_table)
    assert field.column not in {column.name for column in columns}
    try:
        with (
            patch.object(options, "local_fields", [f for f in options.local_fields if f != field]),
            patch.object(
                options,
                "db_returning_fields",
                [f for f in options.db_returning_fields if f != field],
            ),
        ):
            options._expire_cache()
            yield
    finally:
        options._expire_cache()


@contextmanager
def before_identifier_systems():
    """Current code names an identifier's external system (patients.0004), which this schema has
    not: give it an empty column for the historical seed, dropped before the upgrade."""
    options = PatientIdentifier._meta
    column = options.get_field("system").column
    with connection.cursor() as cursor:
        columns = connection.introspection.get_table_description(cursor, options.db_table)
        assert column not in {known.name for known in columns}
        cursor.execute(f"ALTER TABLE {options.db_table} ADD COLUMN {column} bigint")
    try:
        yield
        assert not PatientIdentifier.objects.exclude(system_id=None).exists()
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {options.db_table} DROP COLUMN {column}")


def earlier_snapshot():
    with earlier_block_columns():
        original = record_snapshot()
    # Compare every historical column, plus the only valid upgraded origin.
    for block in original[Block._meta.label]:
        block["received"] = False
    return original


def record_snapshot():
    models = (
        Lab,
        User,
        Client,
        Patient,
        Case,
        Part,
        Grossing,
        Block,
        Slide,
        AuditEvent,
        AccessRecord,
    )
    return {model._meta.label: list(model.objects.order_by("pk").values()) for model in models}


def test_existing_laboratory_survives_upgrade_rollback_and_repeated_setup(client):
    with schema_at(None):
        assert Assignment._meta.db_table not in connection.introspection.table_names()
        setup()
        case = ordinary_case()
        before = earlier_snapshot()
        migrate_to(LATEST)
        assert not Assignment.objects.exists()
        assert record_snapshot() == before
        for _ in range(2):
            assert "Nothing to change" in setup()
            assert record_snapshot() == before
        with pytest.raises(CommandError, match="Refusing to reset"):
            command("reset_demo", interactive=False)
        assert record_snapshot() == before
        reviewer = User.objects.get(username="valley_keeper")
        assert list(unassigned_cases(reviewer).values_list("pk", flat=True)) == [case.pk]
        # No assignment or assignment-targeted history yet, despite populated case and audit tables.
        migrate_to(None)
        assert Assignment._meta.db_table not in connection.introspection.table_names()
        assert earlier_snapshot() == before
    assert not Assignment.objects.exists()
    client.force_login(reviewer)
    page = client.get(reverse("signout:case", args=[case.pk]))
    assert page.status_code == 200
    assert b"<li>Demonstration record</li>" not in page.content
    assert case.number.encode() in page.content


def demo_case(ref):
    return Case.objects.get(submitter_reference=f"DEMO-REQ-{ref:03d}", is_demonstration=True)


def seed_layout(*, further_work=True, screening=True):
    reviewer = User.objects.get(username="demo_pathologist")
    expected = {
        ("DEMO-REQ-003", "demo_pathologist", "demo_pathologist"),
        ("DEMO-REQ-013", "demo_pathologist", "demo_pathologists_assistant"),
        ("DEMO-REQ-014", "demo_pathologist", "demo_pathologists_assistant"),
    }
    if further_work:
        expected.add(("DEMO-REQ-017", "demo_pathologist", "demo_pathologist"))
    assignments = Assignment.objects.values_list(
        "case__submitter_reference", "pathologist__username", "assigned_by__username"
    )
    assert Assignment.objects.count() == len(expected) and set(assignments) == expected
    assert set(Assignment.objects.values_list("sequence", "reason", "replaces_id")) == {
        (1, "", None)
    }
    mine = worklist_cases(reviewer, reviewer.pk)
    worklist = {
        ("DEMO-REQ-003", "ready_for_review"),
        ("DEMO-REQ-013", "in_histology"),
        ("DEMO-REQ-014", "in_histology"),
    }
    if further_work:
        worklist.add(("DEMO-REQ-017", FURTHER_WORK))
    assert set(mine.values_list("submitter_reference", "status")) == worklist
    waiting = unassigned_cases(reviewer)
    expected_count = 24 if screening else 20
    # Every example except the assigned cases and the cancelled DEMO-REQ-008.
    assert waiting.count() == expected_count - 1 - len(expected)
    assert set(
        waiting.filter(
            submitter_reference__in=[f"DEMO-REQ-{index:03d}" for index in range(21, 25)]
        ).values_list("submitter_reference", "status")
    ) == (
        {(f"DEMO-REQ-{index:03d}", "in_histology") for index in range(21, 25)}
        if screening
        else set()
    )
    assert not waiting.filter(submitter_reference="DEMO-REQ-008").exists()
    # The signout seed takes no histology step; the histology seed brings DEMO-REQ-016 to ready
    # for review and leaves it unassigned (the dashboards' Unassigned cases ready for review).
    assert set(
        waiting.filter(status="ready_for_review").values_list("submitter_reference", flat=True)
    ) == {"DEMO-REQ-016"}
    # The clinical cases take no pathologist and are in none of these lists (clinical.seed).
    total = expected_count + 2 if screening else expected_count
    assert Case.objects.count() == Case.objects.filter(is_demonstration=True).count() == total
    events = AuditEvent.objects.filter(object_type="signout.assignment")
    assert sorted(events.values_list("action", flat=True)) == ["case.assigned"] * 2 + [
        "case.taken"
    ] * (2 if further_work else 1)
    assert set(events.values_list("object_id", flat=True)) == {
        str(pk) for pk in Assignment.objects.values_list("pk", flat=True)
    }


def test_upgrading_a_previous_demonstration_keeps_its_cases_and_seed_seal(monkeypatch):
    current_hooks = corrections.CASE_LEFT_HOOKS
    current_stages = case_status.STAGES
    current_slide_links = (links.checked_locked, links.rejected_locked, links.replaced_locked)
    current_pinned_revision = links.pinned_revision
    accession = case_seed.accession_receipt
    seed_cases = case_seed.seed_records

    def historical_accession(**values):
        # The earlier seed accessioned the GYN example before history could be supplied.
        values.pop("gynecology", None)
        return accession(**values)

    def historical_cases(ctx):
        # The earlier demo had ordinary cases under CONSULT. Use the supported
        # unsigned type change so the seed keeps its original ids and numbers.
        from catalog.tests.kinds import CASE_TYPE

        keeper = User.objects.get(username="demo_supervisor")
        kind = CaseType.objects.get(code="CONSULT")
        original = CASE_TYPE.change(keeper, kind, kind=CaseKind.SURGICAL)
        seed_cases(ctx)
        CASE_TYPE.change(keeper, original, kind=CaseKind.CONSULTATION)

    with schema_at(None):
        assert CopyRecipient._meta.db_table not in connection.introspection.table_names()
        assert Order._meta.db_table not in connection.introspection.table_names()
        assert DispatchLine._meta.db_table not in connection.introspection.table_names()
        assert GynecologyHistory._meta.db_table not in connection.introspection.table_names()
        assert Entry._meta.db_table not in connection.introspection.table_names()
        with (
            historical_case_stages(FURTHER_WORK),
            earlier_block_columns(),
            before_identifier_systems(),
            before_lots(),
            monkeypatch.context() as previous,
        ):
            previous.setattr(guards, "outstanding", DispatchLine.objects.none)
            previous.setattr(seeding, "SEED_APPS", OLD_SEED_APPS)
            previous.setattr("core.management.commands.seed_demo.SUPERVISE_CYTOLOGY_ROLES", ())
            previous.setattr("core.management.commands.seed_demo.RESCREEN_CYTOLOGY_ROLES", ())
            previous.setattr(case_seed, "accession_receipt", historical_accession)
            previous.setattr(case_seed, "seed_records", historical_cases)
            # Run the historical seed on the historical schema. Rollback leaves startup
            # registrations and the current histology-to-order links in memory.
            previous.setattr(
                corrections,
                "CASE_LEFT_HOOKS",
                [hook for hook in current_hooks if hook is not delivery.end_for_case],
            )
            assert corrections.CASE_LEFT_HOOKS.count(emergency.end_for_case) == 1
            previous.setattr(links, "checked_locked", lambda **kwargs: None)
            previous.setattr(links, "rejected_locked", lambda **kwargs: None)
            previous.setattr(links, "replaced_locked", lambda **kwargs: None)
            previous.setattr(links, "pinned_revision", lambda slide_id: (False, None))
            command("seed_demo")
            case = with_status(Case.objects.all()).get(pk=demo_case(12).pk)
            assert case.status == "in_histology"
        assert demo.is_sealed(Lab.objects.get())
        assert Case.objects.count() == 20
        assert demo_case(8).cancelled_at is not None
        assert demo_case(7).case_type.kind == demo_case(20).case_type.kind == CaseKind.CONSULTATION
        before = earlier_snapshot()
        assert before[Block._meta.label]
        columns = [
            field.attname
            for field in PatientIdentifier._meta.concrete_fields
            if field.name != "system"
        ]
        identifiers = list(PatientIdentifier.objects.order_by("pk").values(*columns))
        assert identifiers
        migrate_to(LATEST)
        assert list(PatientIdentifier.objects.order_by("pk").values(*columns)) == identifiers
        assert not PatientIdentifier.objects.exclude(system=None).exists()
        assert CopyRecipient._meta.db_table in connection.introspection.table_names()
        assert Order._meta.db_table in connection.introspection.table_names()
        assert Entry._meta.db_table in connection.introspection.table_names()
        assert corrections.CASE_LEFT_HOOKS is current_hooks
        assert current_hooks.count(delivery.end_for_case) == 1
        assert current_hooks.count(emergency.end_for_case) == 1
        assert case_status.STAGES is current_stages
        assert [stage.code for stage in current_stages].count(FURTHER_WORK) == 1
        assert (
            links.checked_locked,
            links.rejected_locked,
            links.replaced_locked,
        ) == current_slide_links
        assert links.pinned_revision is current_pinned_revision
        assert with_status(Case.objects.all()).get(pk=case.pk).status == "in_histology"
        assert record_snapshot() == before
        assert not Block.objects.filter(received=True).exists()
        assert not Entry.objects.exists()
        assert not Consultation.objects.exists()
        assert not GynecologyWorkflow.objects.exists() and not GynecologyHistory.objects.exists()
        assert not Assignment.objects.exists()
        # Every case but DEMO-REQ-008, which the seed cancels: in no list of work.
        assert unassigned_cases(User.objects.get(username="demo_pathologist")).count() == 19
        command("seed_demo")
        seed_layout(further_work=False, screening=False)
        assert not Entry.objects.exists()
        assert not Consultation.objects.exists()
        assert demo_case(6).case_type.code == "GYN"
        assert not GynecologyAuthority.objects.exists() and not GynecologyChoice.objects.exists()
        assert not has_capability(
            User.objects.get(username="demo_pathologist"), SUPERVISE_CYTOLOGY_CAPABILITY
        )
        assert not Order.objects.exists()
        assert not GynecologyWorkflow.objects.exists() and not GynecologyHistory.objects.exists()
        assert demo.is_sealed(Lab.objects.get())
        for model in (Case, Part, Patient):
            assert list(model.objects.order_by("pk").values()) == before[model._meta.label]


# The guards of the assignment migrations: 0001's guard, and 0002's (the rules of the assignments,
# which later migrations of the app do not protect).
@pytest.mark.parametrize(("installed", "attempt"), [(FIRST, None), (ASSIGNMENT_RULES, FIRST)])
@pytest.mark.parametrize("retained", ["row", "audit", "access"])
def test_each_reverse_guard_protects_rows_and_each_history_independently(
    installed, attempt, retained
):
    with schema_at(installed):
        setup()
        keeper = User.objects.get(username="valley_keeper")
        if retained == "row":
            case = ordinary_case()
            person = User.objects.create_user("valley_pathologist", password=PASSWORD)
            person.groups.add(Group.objects.get(name="pathologist"))
            # A row on its own isolates the row guard from the audit guard.
            Assignment.objects.create(case=case, pathologist=person, assigned_by=keeper, sequence=1)
        elif retained == "audit":
            AuditEvent.objects.create(
                actor=keeper,
                object_type="signout.assignment",
                object_id="17",
                action="case.assigned",
            )
        else:
            AccessRecord.objects.create(
                account=keeper,
                capacity=AccessRecord.Capacity.LABORATORY,
                kind=AccessKind.RECORD,
                object_type="signout.assignment",
                object_id="17",
            )
        message = f"Refusing to unapply signout.{installed[:4]}"
        with pytest.raises(DatabaseError, match=message):
            migrate_to(attempt)
        assert ("signout", installed) in MigrationExecutor(connection).loader.applied_migrations
        assert Assignment.objects.count() == int(retained == "row")
        assert AuditEvent.objects.filter(object_type="signout.assignment").count() == int(
            retained == "audit"
        )
        assert AccessRecord.objects.filter(object_type="signout.assignment").count() == int(
            retained == "access"
        )


def test_seed_rerun_and_two_resets_restore_the_demonstration_assignments():
    command("seed_demo")
    seed_layout()
    before = list(Assignment.objects.order_by("pk").values())
    events = set(AuditEvent.objects.values_list("pk", flat=True))
    command("seed_demo")
    assert list(Assignment.objects.order_by("pk").values()) == before
    assert set(AuditEvent.objects.values_list("pk", flat=True)) == events
    for _ in range(2):
        reviewer = User.objects.get(username="demo_pathologist")
        take_case(actor=reviewer, case_id=demo_case(1).pk, seen=None)
        assert Assignment.objects.count() == 5
        command("reset_demo", interactive=False)
        seed_layout()
        assert demo.is_sealed(Lab.objects.get())


def test_seed_rerun_preserves_a_level_cut_by_a_visitor():
    command("seed_demo")
    case = demo_case(12)
    block = Block.objects.get(part__case=case)
    last = Slide.objects.filter(block=block).order_by("-number").first()
    (slide,) = cut_slides(
        actor=User.objects.get(username="demo_supervisor"),
        case_id=case.pk,
        cuts=[Cut(block.pk, last.number + 1, 1)],
        kind="level",
        stain=Stain.objects.get(is_default=True).pk,
    )
    assert slide.stained_at is None and slide.checked_at is None
    assert with_status(Case.objects.all()).get(pk=case.pk).status == "in_histology"
    history = AuditEvent.objects.filter(object_type="histology.slide", object_id=str(slide.pk))
    previous = list(history.values_list("pk", flat=True))
    command("seed_demo")
    slide.refresh_from_db()
    observed = {
        "stained_by": slide.stained_by.username if slide.stained_at else None,
        "checked_by": slide.checked_by.username if slide.checked_at else None,
        "new_events": sorted(history.exclude(pk__in=previous).values_list("action", flat=True)),
        "stage": with_status(Case.objects.all()).get(pk=case.pk).status,
    }
    assert observed == {
        "stained_by": None,
        "checked_by": None,
        "new_events": [],
        "stage": "in_histology",
    }


def test_demo_markers_follow_case_and_patient_on_both_lists_forms_and_notice(client):
    command("seed_demo")
    assigned, free = demo_case(3), demo_case(1)
    reviewer = User.objects.get(username="demo_pathologist")
    client.force_login(reviewer)
    for name, case in (("worklist", assigned), ("unassigned", free)):
        response = client.get(reverse(f"signout:{name}"))
        assert response.status_code == 200
        assert f">{case.number}</a> (demonstration)" in response.content.decode()
        assert f">{case.patient.number}</a> (demonstration)" in response.content.decode()
    for name in ("case", "take"):
        response = client.get(reverse(f"signout:{name}", args=[free.pk]))
        assert response.status_code == 200
        assert b"<li>Demonstration record</li>" in response.content
    response = client.post(reverse("signout:take-now", args=[free.pk]), {"seen": "0"}, follow=True)
    assert response.status_code == 200
    notices = [str(message) for message in response.context["messages"]]
    assert any(f"{free.number} (demonstration)" in notice for notice in notices), notices
    client.force_login(User.objects.get(username="demo_supervisor"))
    for case in (demo_case(12), assigned):
        response = client.get(reverse("signout:assign", args=[case.pk]))
        assert response.status_code == 200
        assert b"<li>Demonstration record</li>" in response.content
