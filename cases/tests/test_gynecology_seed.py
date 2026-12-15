"""Synthetic gynecologic history is recorded with the demonstration accession."""

from io import StringIO

import pytest
from django.apps import apps
from django.contrib.auth.management import create_permissions
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts.models import User
from accounts.roles import SUPERVISE_CYTOLOGY_CAPABILITY, has_capability
from cases.models import Case
from cases.seed import DEMO_CONFIRMATION, DEMO_RELEASE, demo_cases
from cases.tests.conftest import PASSWORD
from catalog.gynecology import authority_for, decide_authority, update_choice
from catalog.models import GynecologyAuthority, GynecologyChoice
from core import demo
from core.models import Announcement, AuditEvent, Lab, SignOff
from cytology.gynecology import history_for_case, record_history
from cytology.models import (
    GynecologyHistory,
    GynecologyScreen,
    GynecologyWorkflow,
    Screening,
    WorkloadDay,
    WorkloadLimit,
    WorkloadPolicy,
)
from cytology.primary import review
from cytology.queues import screening_cases
from histology.models import Slide
from jobs.models import Notice
from reports.models import GynecologyRelease, Report
from reports.selectors import preview_gynecology
from signout.models import Assignment
from signout.services import take_case

pytestmark = pytest.mark.django_db
EXAMPLE = "DEMO-REQ-006"


@pytest.fixture(autouse=True)
def demo_environment(settings, monkeypatch):
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", PASSWORD + "-admin")
    monkeypatch.setenv("SETUP_ADMIN_PASSWORD", PASSWORD + "-admin")
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")


def command(name, **options):
    output = StringIO()
    call_command(name, stdout=output, stderr=output, verbosity=0, **options)


def seed_example():
    command("seed_demo")
    return demo_cases((EXAMPLE,))[EXAMPLE]


def test_fresh_seed_records_one_attributed_history_and_leaves_first_slide_waiting():
    case = seed_example()
    assert Case.objects.count() == Case.objects.filter(is_demonstration=True).count() == 22
    assert set(GynecologyWorkflow.objects.values_list("case__submitter_reference", flat=True)) == {
        EXAMPLE,
        DEMO_CONFIRMATION,
        DEMO_RELEASE,
    }
    part = case.parts.get()
    actor = User.objects.get(username="demo_client_services")
    history = history_for_case(actor, case.pk)
    (entry,) = history.history
    assert entry.number == 1 and entry.previous_id is None and entry.recorded_by_id == actor.pk
    assert entry.prior_abnormal_reports == "Synthetic requisition mentions a prior abnormal report."
    assert entry.adjunct_tests == "Synthetic request for adjunct marker testing."
    assert entry.last_menstrual_period == entry.treatment == entry.biopsy == ""
    assert entry.other_history == [
        {"label": "Previous report supplied", "value": "Synthetic response. Summary only."},
        {"label": "Additional requisition context", "value": ""},
    ]
    assert entry.preparations == {part.pk: "liquid_based"}
    (source,) = history.parts
    assert source.part_id == part.pk and source.preparation == "liquid_based"
    assert not source.rejected and not source.has_slides
    assert not Slide.objects.filter(part__case=case).exists()
    assert not Screening.objects.filter(case=case).exists()

    event = AuditEvent.objects.get(action="cytology.gynecology_recorded", object_id=str(entry.pk))
    assert event.object_type == "cytology.gynecologyhistory" and event.object_id == str(entry.pk)
    assert event.actor_id == actor.pk
    assert event.after["case"] == case.pk and event.after["preparations"] == {
        str(part.pk): "liquid_based"
    }
    assert {"patient", "patient_id"}.isdisjoint(event.after)

    reader = User.objects.get(username="demo_cytotechnologist")
    assert history_for_case(reader, case.pk).current == entry
    assert history_for_case(reader, case.pk).evidence == ""
    with pytest.raises(PermissionDenied):
        record_history(
            actor=reader,
            case_id=case.pk,
            preparations=entry.preparations,
            evidence=history.evidence,
        )
    portal = User.objects.get(username="demo_client")
    with pytest.raises(PermissionDenied):
        history_for_case(portal, case.pk)


def test_reseed_preserves_visitor_history_and_sealed_reset_restores_example():
    case = seed_example()
    assert demo.is_sealed(Lab.objects.get())
    actor = User.objects.get(username="demo_client_services")
    first = history_for_case(actor, case.pk)
    record_history(
        actor=actor,
        case_id=case.pk,
        preparations=first.current.preparations,
        prior_abnormal_reports=first.current.prior_abnormal_reports,
        adjunct_tests="Synthetic visitor request.",
        other_history=first.current.other_history,
        evidence=first.evidence,
        reason="Synthetic correction from the visitor's requisition.",
    )
    visitor = history_for_case(actor, case.pk)
    events = AuditEvent.objects.filter(object_type="cytology.gynecologyhistory").order_by(
        "occurred_at", "pk"
    )
    before = list(events.values())
    assert [event["action"] for event in before] == [
        "cytology.gynecology_recorded",
        "cytology.gynecology_recorded",
        "cytology.gynecology_recorded",
        "cytology.gynecology_corrected",
    ]

    assert seed_example().pk == case.pk
    assert history_for_case(actor, case.pk) == visitor
    assert list(events.values()) == before

    command("reset_demo", interactive=False)
    assert demo.is_sealed(Lab.objects.get())
    restored = demo_cases((EXAMPLE,))[EXAMPLE]
    actor = User.objects.get(username="demo_client_services")
    (entry,) = history_for_case(actor, restored.pk).history
    assert entry.number == 1 and entry.adjunct_tests == first.current.adjunct_tests
    assert entry.other_history == first.current.other_history
    assert entry.preparations == {restored.parts.get().pk: "liquid_based"}
    assert list(events.values_list("action", flat=True)) == ["cytology.gynecology_recorded"] * 3


def test_setup_lab_creates_no_demonstration_history():
    command(
        "setup_lab",
        lab_name="Example Valley Laboratory",
        admin_username="valley_keeper",
        admin_email="keeper@example.invalid",
    )
    assert not Case.objects.exists()
    assert not GynecologyWorkflow.objects.exists()
    assert not GynecologyHistory.objects.exists()
    assert not GynecologyChoice.objects.exists() and not GynecologyAuthority.objects.exists()
    assert not demo.is_sealed(Lab.objects.get())


def check_queues():
    screener = User.objects.get(username="demo_cytotechnologist")
    reviewer = User.objects.get(username="demo_pathologist")
    keeper = User.objects.get(username="demo_supervisor")
    assert demo.is_sealed(Lab.objects.get())
    assert has_capability(reviewer, SUPERVISE_CYTOLOGY_CAPABILITY)
    decision = GynecologyAuthority.objects.get()
    assert decision.user == screener and decision.created_by == keeper and decision.granted
    assert set(
        GynecologyChoice.objects.values_list("kind", "wording", "is_negative", "allow_release")
    ) == {
        ("adequacy", "Demo adequacy A", False, False),
        ("interpretation", "Demo category I", False, False),
        ("interpretation", "Demo category II", True, True),
    }
    cases = demo_cases((EXAMPLE, DEMO_CONFIRMATION, DEMO_RELEASE))
    assert list(screening_cases(screener, "gynecology")) == [cases[EXAMPLE].pk]
    assert not review(screener, cases[EXAMPLE].pk).history
    assert not Assignment.objects.filter(case__in=cases.values()).exists()
    for key, actor, queue in (
        (DEMO_CONFIRMATION, reviewer, "confirmation"),
        (DEMO_RELEASE, screener, "direct"),
    ):
        case = cases[key]
        assert list(screening_cases(actor, queue)) == [case.pk]
        reading = review(actor, case.pk)
        assert reading.route == queue and not reading.reasons
        assert reading.current.recorded_by_id == screener.pk
        assert reading.current.number == 1 and reading.current.parts[0].slides[0].checked
    assert not SignOff.objects.exists() and not Report.objects.exists()
    assert not GynecologyRelease.objects.exists() and not Notice.objects.exists()


def test_fresh_screening_examples_can_be_reviewed_without_signing():
    seed_example()
    check_queues()
    cases = demo_cases((DEMO_CONFIRMATION, DEMO_RELEASE))
    reviewer = User.objects.get(username="demo_pathologist")
    screener = User.objects.get(username="demo_cytotechnologist")
    confirmation = cases[DEMO_CONFIRMATION]
    with pytest.raises(PermissionDenied):
        preview_gynecology(reviewer, confirmation.pk)
    take_case(actor=reviewer, case_id=confirmation.pk, seen=None)
    for actor, case, route in (
        (reviewer, confirmation, "confirmation"),
        (screener, cases[DEMO_RELEASE], "direct"),
    ):
        preview = preview_gynecology(actor, case.pk)
        assert not preview.blockers and preview.seen and not preview.revealed
        assert preview.content["gynecology"]["route"] == route
    assert not SignOff.objects.exists() and not Report.objects.exists()
    assert not Notice.objects.exists()


def test_rerun_preserves_withdrawals_and_catalog_changes_until_reset():
    seed_example()
    screener = User.objects.get(username="demo_cytotechnologist")
    keeper = User.objects.get(username="demo_supervisor")
    reviewer = User.objects.get(username="demo_pathologist")
    withdrawal = decide_authority(
        actor=keeper,
        user_id=screener.pk,
        expected_revision=1,
        granted=False,
        reason="Synthetic withdrawal.",
    )
    reviewer.user_permissions.remove(
        reviewer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    )
    category = GynecologyChoice.objects.get(allow_release=True)
    update_choice(
        actor=keeper,
        choice_id=category.pk,
        expected_revision=1,
        is_active=False,
        reason="Synthetic retirement.",
    )
    before = list(GynecologyScreen.objects.order_by("pk").values())
    command("seed_demo")
    with pytest.raises(CommandError, match="REFUSING TO PUBLISH") as error:
        command("seed_demo", announce_accounts=True)
    assert "demo_cytotechnologist" in str(error.value) and "demo_pathologist" in str(error.value)
    assert not Announcement.objects.exists()
    category.refresh_from_db()
    assert category.revision == 2 and not category.is_active
    assert authority_for(screener.pk) == withdrawal
    assert not has_capability(User.objects.get(pk=reviewer.pk), SUPERVISE_CYTOLOGY_CAPABILITY)
    assert not screening_cases(screener, "direct").exists()
    assert list(GynecologyScreen.objects.order_by("pk").values()) == before
    command("reset_demo", interactive=False, announce_accounts=True)
    check_queues()
    assert Announcement.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_upgrading_a_sealed_intake_demo_does_not_add_grants_or_change_routes(monkeypatch):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(
            [
                ("accounts", "0006_review_access_records"),
                ("catalog", "0006_marker_catalog"),
                ("cytology", "0005_gynecology_history"),
            ]
        )
        with monkeypatch.context() as previous:
            previous.setattr("core.management.commands.seed_demo.SUPERVISE_CYTOLOGY_ROLES", ())
            previous.setattr("cytology.seed.seed_setup", lambda ctx: None)
            previous.setattr("cytology.screening.hold_workload", lambda user_id: None)
            case = seed_example()
        assert demo.is_sealed(Lab.objects.get())
        history = GynecologyHistory.objects.values().get(case=case)
        screening = Screening.objects.values().get()
        grants = sorted(
            User.user_permissions.through.objects.values_list("user_id", "permission_id")
        )
    finally:
        MigrationExecutor(connection).migrate(heads)
        create_permissions(apps.get_app_config("accounts"), verbosity=0)
    assert seed_example().pk == case.pk
    with pytest.raises(CommandError, match="REFUSING TO PUBLISH"):
        command("seed_demo", announce_accounts=True)
    assert (
        not Announcement.objects.exists()
        and not User.objects.filter(credentials_locked=True).exists()
    )
    assert (
        sorted(User.user_permissions.through.objects.values_list("user_id", "permission_id"))
        == grants
    )
    assert Case.objects.count() == 20 and GynecologyWorkflow.objects.get().pk == case.pk
    assert GynecologyHistory.objects.values().get() == history
    assert Screening.objects.values().get() == screening
    assert not GynecologyChoice.objects.exists() and not GynecologyAuthority.objects.exists()
    assert not GynecologyScreen.objects.exists()
    assert not any(model.objects.exists() for model in (WorkloadPolicy, WorkloadLimit, WorkloadDay))
