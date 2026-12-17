"""Only the new, sealed demonstration gets an unsigned marker result."""

import pytest
from django.core.exceptions import PermissionDenied

from accounts.models import User
from cases.seed import demo_cases
from catalog import seed as catalog_seed
from catalog.services import create_marker_choice
from core.models import AuditEvent
from further_work.models import Order, PanelOrder
from further_work.seed import CASE_REFERENCE
from histology.models import Slide
from reports.models import ReportVersion
from signout import marker_selectors, markers
from signout.models import Assignment, MarkerResultRevision

from .test_review_round1_upgrade import command, isolated_settings  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def example():
    case = demo_cases((CASE_REFERENCE,))[CASE_REFERENCE]
    reviewer = User.objects.get(username="demo_pathologist")
    return case, reviewer, marker_selectors.outputs(reviewer, case.pk)


def snapshot():
    models = (Slide, Assignment, Order, PanelOrder, MarkerResultRevision, AuditEvent)
    return {model: list(model.objects.order_by("pk").values()) for model in models}


def check_result():
    case, reviewer, (entered, empty) = example()
    saved = MarkerResultRevision.objects.get()
    assert CASE_REFERENCE == "DEMO-REQ-017" and case.is_demonstration
    assert saved.case == case and saved.recorded_by == reviewer
    assert saved.assignment == Assignment.objects.get(case=case, pathologist=reviewer)
    assert saved.target_id is saved.completion_id is saved.previous_id is None
    assert saved.slide_id == entered.slide_id and saved.slide.checked_at
    assert saved.stain_revision == saved.slide.stain_revision
    assert entered.may_edit and entered.current.pk == saved.pk
    assert empty.may_edit and not empty.history and empty.completion_id is None
    assert entered.current.choice == {
        "code": "DEMO-A",
        "name": "Demonstration result A",
        "revision": 1,
    }
    assert saved.narrative == "Demonstration entry with invented values and units."
    assert (saved.intensity, saved.proportion) == ("+0.00", "1.250")
    assert saved.intensity_unit == saved.proportion_unit == "demo units"
    event = AuditEvent.objects.get(action="marker.recorded")
    assert event.actor == reviewer and event.object_id == str(saved.pk)
    assert event.after["choice_revision"] == saved.choice_revision_id
    assert Slide.objects.filter(part__case=case).count() == 7
    assert Order.objects.filter(case=case).count() == 2
    assert not PanelOrder.objects.exists() and not ReportVersion.objects.exists()


def test_new_demo_and_reset_have_one_entry_and_reseed_respects_a_visitor_withdrawal():
    assert "Skipped" not in command("seed_demo")
    check_result()
    before = snapshot()
    command("seed_demo")
    assert snapshot() == before

    case, reviewer, (entered, _) = example()
    page = marker_selectors.editor(reviewer, case.pk, slide_id=entered.slide_id)
    markers.withdraw_result(
        actor=reviewer,
        case_id=case.pk,
        slide_id=entered.slide_id,
        token=page.token,
        reason="Visitor withdrawal",
    )
    edited = snapshot()
    command("seed_demo")
    assert snapshot() == edited
    assert not any(row.current for row in example()[2])

    command("reset_demo", interactive=False)
    check_result()


def test_existing_wording_cannot_supply_an_example_even_if_the_code_matches(monkeypatch):
    def visitor_choice(ctx):
        create_marker_choice(
            actor=User.objects.get(username="demo_supervisor"), code="DEMO-A", name="Visitor choice"
        )

    with monkeypatch.context() as previous:
        previous.setattr(catalog_seed, "seed_records", visitor_choice)
        command("seed_demo")
    assert len(example()[2]) == 2 and not MarkerResultRevision.objects.exists()
    before = snapshot()
    command("seed_demo")
    assert snapshot() == before


def test_declined_example_preserves_further_work_and_is_never_backfilled(monkeypatch):
    def refuse(**kwargs):
        raise PermissionDenied

    with monkeypatch.context() as previous:
        previous.setattr(markers, "save_result", refuse)
        assert "Skipped the demonstration marker result" in command("seed_demo")
    case, _, rows = example()
    assert len(rows) == 2 and not MarkerResultRevision.objects.exists()
    assert Order.objects.filter(case=case).count() == 2
    before = snapshot()
    command("seed_demo")
    assert snapshot() == before
