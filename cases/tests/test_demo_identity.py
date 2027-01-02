"""A seed never touches a visitor's work (review CC-16): each demonstration case has an identity a
visitor cannot edit (its submission id, derived from its example's key: cases.seed.demo_cases), and
the seeds of cases, histology, signout and emergency find their examples by it alone, never by the
submitter's reference a correction may change; a demonstration an earlier release seeded gets
nothing until its reset. The independent review's reproduction is adopted.
Synthetic data only."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse

from accounts.models import User
from cases.models import Case
from cases.seed import DEMO_OUTSIDE_MIXED, DEMO_RELEASE, demo_cases, demo_submission
from cases.tests import issued
from codes.models import CodedValue
from emergency.models import EmergencyUse
from histology.models import Grossing, Slide
from signout.models import Assignment

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "synthetic-demo-password-731!"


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


def seed():
    call_command("seed_demo", verbosity=0, stdout=StringIO(), stderr=StringIO())


def visitor_changes(case, **values):
    from cases.tests.test_corrections_concurrency import details_of

    case = Case.objects.get(pk=case.pk)
    return issued.correct_case(
        actor=User.objects.get(username="demo_client_services"),
        case_id=case.pk,
        expected_revision=case.revision,
        expected_patient=case.patient_id,
        reason="Synthetic visitor corrected the requisition.",
        **details_of(case, **values),
    )


def case_work(case):
    return {
        "grossing": list(Grossing.objects.filter(part__case=case).values_list("pk", flat=True)),
        "slides": list(Slide.objects.filter(part__case=case).values_list("pk", flat=True)),
        "assignments": list(Assignment.objects.filter(case=case).values_list("pk", flat=True)),
        "emergency_uses": list(EmergencyUse.objects.filter(case=case).values_list("pk", flat=True)),
    }


def test_reseed_preserves_work_after_two_clients_correct_their_reference():
    seed()
    found = demo_cases(["DEMO-REQ-003", "DEMO-REQ-006"])
    ready, waiting = found["DEMO-REQ-003"], found["DEMO-REQ-006"]
    visitor_changes(ready, submitter_reference="SYN-REVISED-003")
    visitor_changes(waiting, submitter_reference="DEMO-REQ-003")
    before = case_work(waiting)
    assert not any(before.values())
    seed()
    waiting.refresh_from_db()
    assert waiting.submitter_reference == "DEMO-REQ-003"
    assert case_work(waiting) == before
    # Each example is still found as itself, whatever its reference reads now.
    again = demo_cases(["DEMO-REQ-003", "DEMO-REQ-006"])
    assert again["DEMO-REQ-003"].pk == ready.pk and again["DEMO-REQ-006"].pk == waiting.pk
    assert Case.objects.filter(is_demonstration=True).count() == 27


def test_every_demonstration_case_carries_its_own_identity():
    seed()
    keys = [f"DEMO-REQ-{index:03d}" for index in range(1, 26)]
    found = demo_cases(keys)
    assert set(found) == set(keys)
    for key, case in found.items():
        assert case.submission_id == demo_submission(key)


def test_seeded_workflows_keep_their_turnaround_targets_and_site_codes(client):
    seed()
    client.force_login(User.objects.get(username="demo_supervisor"))
    examples = demo_cases(("DEMO-REQ-003", DEMO_OUTSIDE_MIXED, DEMO_RELEASE))
    for key, expected in (
        ("DEMO-REQ-003", "2 working days from receipt"),
        (DEMO_OUTSIDE_MIXED, "3 working days from receipt"),
        (DEMO_RELEASE, "5 working days from collection"),
    ):
        case = examples[key]
        page = client.get(reverse("cases:detail", args=[case.pk]))
        assert page.status_code == 200
        facts = page.context["case"]
        assert facts.consultation_workflow == (key == DEMO_OUTSIDE_MIXED)
        assert facts.gynecology_workflow == (key == DEMO_RELEASE)
        assert page.context["due"].target.text == expected
    site = CodedValue.objects.get(case=examples["DEMO-REQ-003"], part__designator="A")
    assert site.code == "DS-002" and site.removed_at is None


def test_a_case_seeded_by_an_earlier_release_is_no_example(accessioner, accession_args):
    """Review CC-16: a case with a random submission id is never taken for an example by its
    submitter's reference, which a visitor may have corrected."""
    from cases.services import accession_case

    accession_case(
        actor=accessioner,
        demonstration=True,
        **accession_args(submitter_reference="DEMO-REQ-007"),
    )
    assert demo_cases(["DEMO-REQ-007"]) == {}


def test_a_demonstration_an_earlier_release_seeded_gets_no_case_and_no_work(monkeypatch):
    """The seed of the release before example identities, as it ran (no submission id, no
    corrections), then the seeds of this one: they add no case, no correction and no work."""
    from cases import seed as case_seed
    from cases.models import CaseCorrection

    accession = case_seed.accession_receipt

    def earlier_accession(**values):
        values.pop("submission_id", None)
        return accession(**values)

    with monkeypatch.context() as earlier:
        earlier.setattr(case_seed, "accession_receipt", earlier_accession)
        earlier.setattr(case_seed, "_seed_corrections", lambda ctx, actor: None)
        # This release predates the example block and two slides received at intake.
        earlier.setattr(case_seed, "DEMO_OUTSIDE_MIXED", None)
        earlier.setattr(case_seed, "DEMO_SEND_OUT_CASES", {})
        earlier.setattr("histology.seed.seed_records", lambda ctx: None)
        earlier.setattr("cytology.seed.seed_setup", lambda ctx: None)
        earlier.setattr("core.management.commands.seed_demo.SUPERVISE_CYTOLOGY_ROLES", ())
        earlier.setattr("core.management.commands.seed_demo.RESCREEN_CYTOLOGY_ROLES", ())
        earlier.setattr("signout.seed.seed_records", lambda ctx: None)
        earlier.setattr("emergency.seed.seed_records", lambda ctx: None)
        earlier.setattr("clinical.seed.seed_records", lambda ctx: None)
        seed()
    assert case_seed.seeded_by_an_earlier_release()

    def everything():
        demo = Case.objects.filter(is_demonstration=True)
        return {
            "cases": sorted(demo.values_list("pk", flat=True)),
            "corrections": CaseCorrection.objects.count(),
            "grossing": Grossing.objects.count(),
            "slides": Slide.objects.count(),
            "assignments": Assignment.objects.count(),
            "emergency_uses": EmergencyUse.objects.count(),
        }

    before = everything()
    assert len(before["cases"]) == 20 and not any(
        before[name] for name in ("corrections", "grossing", "slides", "assignments")
    )
    seed()
    assert everything() == before
