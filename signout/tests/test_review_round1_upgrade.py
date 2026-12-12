"""Independent PostgreSQL checks for the assignment upgrade and demonstration commands."""

from contextlib import contextmanager
from io import StringIO

import pytest
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.tests.conftest import PASSWORD
from cases import corrections
from cases.models import Case, Part
from cases.services import accession_case
from cases.status import with_status
from catalog.models import CaseType, Fixative, Priority, Procedure, SexValue, Stain
from clients.models import Client
from core import demo, seeding
from core.models import AccessKind, AccessRecord, AuditEvent, Lab
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Grossing, Slide
from patients.models import Patient
from patients.services import create_patient
from reports import delivery
from reports.models import CopyRecipient
from signout.models import Assignment
from signout.selectors import unassigned_cases, worklist_cases
from signout.services import take_case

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
        before = record_snapshot()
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
        assert record_snapshot() == before
    assert not Assignment.objects.exists()
    client.force_login(reviewer)
    page = client.get(reverse("signout:case", args=[case.pk]))
    assert page.status_code == 200
    assert b"<li>Demonstration record</li>" not in page.content
    assert case.number.encode() in page.content


def demo_case(ref):
    return Case.objects.get(submitter_reference=f"DEMO-REQ-{ref:03d}", is_demonstration=True)


def seed_layout():
    reviewer = User.objects.get(username="demo_pathologist")
    expected = {
        ("DEMO-REQ-003", "demo_pathologist", "demo_pathologist"),
        ("DEMO-REQ-013", "demo_pathologist", "demo_pathologists_assistant"),
        ("DEMO-REQ-014", "demo_pathologist", "demo_pathologists_assistant"),
    }
    assignments = Assignment.objects.values_list(
        "case__submitter_reference", "pathologist__username", "assigned_by__username"
    )
    assert Assignment.objects.count() == 3 and set(assignments) == expected
    assert set(Assignment.objects.values_list("sequence", "reason", "replaces_id")) == {
        (1, "", None)
    }
    mine = worklist_cases(reviewer, reviewer.pk)
    assert set(mine.values_list("submitter_reference", "status")) == {
        ("DEMO-REQ-003", "ready_for_review"),
        ("DEMO-REQ-013", "in_histology"),
        ("DEMO-REQ-014", "in_histology"),
    }
    waiting = unassigned_cases(reviewer)
    # Twenty cases, three assigned, and DEMO-REQ-008, which the seed cancels: in no list of work.
    assert waiting.count() == 16
    assert not waiting.filter(submitter_reference="DEMO-REQ-008").exists()
    # The signout seed takes no histology step; the histology seed brings DEMO-REQ-016 to ready
    # for review and leaves it unassigned (the dashboards' Unassigned cases ready for review).
    assert set(
        waiting.filter(status="ready_for_review").values_list("submitter_reference", flat=True)
    ) == {"DEMO-REQ-016"}
    assert Case.objects.count() == Case.objects.filter(is_demonstration=True).count() == 20
    events = AuditEvent.objects.filter(object_type="signout.assignment")
    assert sorted(events.values_list("action", flat=True)) == [
        "case.assigned",
        "case.assigned",
        "case.taken",
    ]
    assert set(events.values_list("object_id", flat=True)) == {
        str(pk) for pk in Assignment.objects.values_list("pk", flat=True)
    }


def test_upgrading_a_previous_demonstration_keeps_its_cases_and_seed_seal(monkeypatch):
    current_hooks = corrections.CASE_LEFT_HOOKS
    with schema_at(None):
        assert CopyRecipient._meta.db_table not in connection.introspection.table_names()
        with monkeypatch.context() as previous:
            previous.setattr(seeding, "SEED_APPS", OLD_SEED_APPS)
            # Rolling back the schema leaves Django's startup registrations in place. Keep the
            # emergency hook for the real cancellation, and exclude the later report delivery hook.
            previous.setattr(
                corrections,
                "CASE_LEFT_HOOKS",
                [hook for hook in current_hooks if hook is not delivery.end_for_case],
            )
            command("seed_demo")
        assert demo.is_sealed(Lab.objects.get())
        assert Case.objects.count() == 20
        assert demo_case(8).cancelled_at is not None
        assert with_status(Case.objects.all()).get(pk=demo_case(12).pk).status == "in_histology"
        before = record_snapshot()
        migrate_to(LATEST)
        assert CopyRecipient._meta.db_table in connection.introspection.table_names()
        assert corrections.CASE_LEFT_HOOKS is current_hooks
        assert current_hooks.count(delivery.end_for_case) == 1
        assert record_snapshot() == before
        assert not Assignment.objects.exists()
        # Every case but DEMO-REQ-008, which the seed cancels: in no list of work.
        assert unassigned_cases(User.objects.get(username="demo_pathologist")).count() == 19
        command("seed_demo")
        seed_layout()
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
        assert Assignment.objects.count() == 4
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
