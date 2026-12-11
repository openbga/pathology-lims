"""A seed never touches a visitor's work (review CC-16): each demonstration case has an identity a
visitor cannot edit (its submission id, derived from its example's key: cases.seed.demo_cases), and
the seeds of cases, histology, signout and emergency find their examples by it, never by the
submitter's reference a correction may change. The independent review's reproduction is adopted.
Synthetic data only."""

from io import StringIO

import pytest
from django.core.management import call_command

from accounts.models import User
from cases import corrections
from cases.models import Case
from cases.seed import demo_cases, demo_submission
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
    return corrections.correct_case(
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
    assert Case.objects.filter(is_demonstration=True).count() == 20


def test_every_demonstration_case_carries_its_own_identity():
    seed()
    keys = [f"DEMO-REQ-{index:03d}" for index in range(1, 21)]
    found = demo_cases(keys)
    assert set(found) == set(keys)
    for key, case in found.items():
        assert case.submission_id == demo_submission(key)


def test_a_case_seeded_by_an_earlier_release_is_found_by_its_reference(accessioner, accession_args):
    from cases.services import accession_case

    legacy = accession_case(
        actor=accessioner,
        demonstration=True,
        **accession_args(submitter_reference="DEMO-REQ-007"),
    )
    assert demo_cases(["DEMO-REQ-007"])["DEMO-REQ-007"].pk == legacy.pk
