"""The sealed demo gets two usable, unsigned call logs through the audited services."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.core.management import call_command
from django.db import connection

from accounts.models import User
from cases.models import Case
from cases.seed import demo_cases
from core import demo
from core.models import AuditEvent, Lab
from reports import calls, seed
from reports.call_models import CallEntry, CallKind
from reports.call_queue import Scope, outstanding_cases
from reports.call_seed import ANSWERED, OUTSTANDING
from reports.models import ReportVersion
from reports.tests.test_call_history import voiding
from signout import seed as assignment_seed
from signout.diagnosis import save_diagnosis
from signout.models import Assignment, Diagnosis
from signout.services import assign_case


@pytest.fixture
def seed_environment(settings, monkeypatch):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    monkeypatch.setenv("DEMO_PASSWORD", "example-seed-fixture-only")
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")
    monkeypatch.setenv("SETUP_ADMIN_PASSWORD", "other-example-seed-password")


def entries():
    """The call log entries of these examples: not the flag on a clinical result (clinical.seed)."""
    return CallEntry.objects.filter(clinical_result=None)


def assert_examples():
    cases = demo_cases((ANSWERED, OUTSTANDING, "DEMO-REQ-003"))
    outstanding, answered = cases[OUTSTANDING], cases[ANSWERED]
    signed_in = User.objects.get(username="demo_pathologist")
    assert list(outstanding_cases(signed_in, Scope.MINE).values_list("pk", flat=True)) == [
        outstanding.pk
    ]
    all_cases = outstanding_cases(User.objects.get(username="demo_supervisor"), Scope.ALL)
    (clinical_flag,) = CallEntry.objects.exclude(clinical_result=None)
    assert set(all_cases.values_list("pk", flat=True)) == {outstanding.pk, clinical_flag.case_id}
    (flag, call) = answered.call_entries.order_by("sequence")
    assert flag.kind == CallKind.RAISED and call.kind == CallKind.RECORDED and call.finding == flag
    assert flag.recorded_at == call.occurred_at <= call.recorded_at
    assert call.clinician_id == answered.ordering_clinician_id
    assert call.recipient_site_id == answered.site_id
    assert call.speaker_id == call.recorded_by_id == signed_in.pk
    (pending_flag,) = outstanding.call_entries.all()
    assert pending_flag.kind == CallKind.RAISED
    assert pending_flag.recorded_by_id == signed_in.pk
    assistant = User.objects.get(username="demo_pathologists_assistant")
    assert flag.assignment.assigned_by_id == pending_flag.assignment.assigned_by_id == assistant.pk
    assert entries().count() == 3
    assert not cases["DEMO-REQ-003"].call_entries.exists()
    assert not ReportVersion.objects.exists()
    assert not Diagnosis.objects.filter(case__in=[outstanding, answered]).exists()
    assert set(
        AuditEvent.objects.filter(action__in=calls.ACTIONS.values()).values_list(
            "action", "after__entry"
        )
    ) == {
        ("case.finding_raised", flag.pk),
        ("case.call_recorded", call.pk),
        ("case.finding_raised", pending_flag.pk),
        ("case.finding_raised", clinical_flag.pk),
    }
    return call


@pytest.mark.django_db
def test_upgraded_sealed_demo_gets_examples_once_and_reset_restores_them(
    monkeypatch, seed_environment
):
    with monkeypatch.context() as previous:
        previous.setattr(seed, "seed_call_logs", lambda _context: None)
        call_command("seed_demo", verbosity=0)
    assert demo.is_sealed(Lab.objects.get())
    assert not entries().exists()
    cases = list(Case.objects.order_by("pk").values())
    assignments = list(Assignment.objects.order_by("pk").values())
    diagnoses = list(Diagnosis.objects.order_by("pk").values())

    call_command("seed_demo", verbosity=0)
    answered = assert_examples()
    assert list(Case.objects.order_by("pk").values()) == cases
    assert list(Assignment.objects.order_by("pk").values()) == assignments
    assert list(Diagnosis.objects.order_by("pk").values()) == diagnoses

    supervisor = User.objects.get(username="demo_supervisor")
    calls.void_call(**voiding(supervisor, answered))
    before = list(CallEntry.objects.order_by("pk").values())
    audit = list(AuditEvent.objects.filter(action__in=calls.ACTIONS.values()).values())
    call_command("seed_demo", verbosity=0)
    assert list(CallEntry.objects.order_by("pk").values()) == before
    assert list(AuditEvent.objects.filter(action__in=calls.ACTIONS.values()).values()) == audit

    call_command("reset_demo", interactive=False, verbosity=0)
    assert_examples()


@pytest.mark.django_db
def test_unsealed_laboratory_does_not_get_call_logs(seed_environment):
    call_command(
        "setup_lab",
        lab_name="Example Pathology Laboratory",
        admin_username="example_keeper",
        admin_email="keeper@example.invalid",
        verbosity=0,
    )
    call_command("seed_demo", verbosity=0)
    assert demo_cases((ANSWERED, OUTSTANDING)).keys() == {ANSWERED, OUTSTANDING}
    assert not demo.is_sealed(Lab.objects.get())
    assert not CallEntry.objects.exists()


@pytest.mark.django_db
def test_reseed_leaves_a_visitor_draft_or_first_assignment_alone(monkeypatch, seed_environment):
    with monkeypatch.context() as previous:
        previous.setattr(seed, "seed_call_logs", lambda _context: None)
        previous.setattr(assignment_seed, "ASSIGNED", (ANSWERED,))
        call_command("seed_demo", verbosity=0)
    cases = demo_cases((ANSWERED, OUTSTANDING))
    pathologist = User.objects.get(username="demo_pathologist")
    supervisor = User.objects.get(username="demo_supervisor")
    manual = assign_case(
        actor=supervisor,
        case_id=cases[OUTSTANDING].pk,
        pathologist=pathologist.pk,
        seen=None,
    )
    drafted = cases[ANSWERED]
    draft = save_diagnosis(
        actor=pathologist,
        case_id=drafted.pk,
        parts=[drafted.parts.order_by("sequence").first().pk],
        text="Synthetic visitor draft.",
    )
    assert not entries().exists()

    call_command("seed_demo", verbosity=0)
    assert not entries().exists()
    assert cases[OUTSTANDING].assignments.get() == manual
    assert draft.revisions.count() == 1
    assert drafted.diagnoses.get().text == "Synthetic visitor draft."


@pytest.mark.django_db(transaction=True)
def test_reseed_rolls_the_call_and_audit_back_when_a_visitor_draft_wins_the_case_lock(
    monkeypatch, seed_environment
):
    with monkeypatch.context() as previous:
        previous.setattr(seed, "seed_call_logs", lambda _context: None)
        call_command("seed_demo", verbosity=0)
    case = demo_cases((OUTSTANDING,))[OUTSTANDING]
    pathologist = User.objects.get(username="demo_pathologist")
    part = case.parts.order_by("sequence").first()
    original = calls.raise_finding

    def visitor():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout TO '5s'")
            return save_diagnosis(
                actor=pathologist, case_id=case.pk, parts=[part.pk], text="Synthetic visitor draft."
            )
        finally:
            connection.close()

    def record(**kwargs):
        if kwargs["case_id"] == case.pk:
            with ThreadPoolExecutor(max_workers=1) as workers:
                future = workers.submit(visitor)
                future.result(timeout=10)
        return original(**kwargs)

    monkeypatch.setattr(calls, "raise_finding", record)
    call_command("seed_demo", verbosity=0)

    assert case.diagnoses.get().text == "Synthetic visitor draft."
    assert not case.call_entries.exists()
    assert not AuditEvent.objects.filter(
        object_type="cases.case", object_id=str(case.pk), action__in=calls.ACTIONS.values()
    ).exists()
    assert entries().count() == 2
