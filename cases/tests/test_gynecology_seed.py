"""Synthetic gynecologic history is recorded with the demonstration accession."""

from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied
from django.core.management import call_command

from accounts.models import User
from cases.models import Case
from cases.seed import demo_cases
from cases.tests.conftest import PASSWORD
from core import demo
from core.models import AuditEvent, Lab
from cytology.gynecology import history_for_case, record_history
from cytology.models import GynecologyHistory, GynecologyWorkflow, Screening
from histology.models import Slide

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
    assert Case.objects.count() == Case.objects.filter(is_demonstration=True).count() == 20
    assert list(GynecologyWorkflow.objects.values_list("pk", flat=True)) == [case.pk]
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

    event = AuditEvent.objects.get(action="cytology.gynecology_recorded")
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
    assert list(events.values_list("action", flat=True)) == ["cytology.gynecology_recorded"]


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
    assert not demo.is_sealed(Lab.objects.get())
