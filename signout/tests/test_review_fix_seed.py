"""PD2 verification against normal histology actions on synthetic demonstrations (adopted from the
reviewer's test_review_fix_seed.py). One expectation follows the coordinator's second-round rule:
an untouched earlier demonstration is left as it is (the seed finishes DEMO-REQ-016 only in the run
that made its histology), where the reviewer's version expected it finished."""

import pytest

from catalog.models import Stain
from catalog.services import create_stain, update_stain
from core import seeding
from core.models import AuditEvent
from histology.checking import handoffs, send_back
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Grossing, Slide
from histology.services import GROSSING_FIELDS, correct_grossing
from signout.tests.test_review_existing_demo import earlier_demonstration, status
from signout.tests.test_review_round1_upgrade import (  # noqa: F401 - isolated_settings is autouse
    User,
    command,
    demo_case,
    isolated_settings,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("stain_choice", ["planned", "different"])
def test_visitor_cut_at_a_missing_seed_position_stays_pending(stain_choice):
    # A configured synthetic demo can have a retired catalog item when first seeded.
    command(
        "setup_lab",
        lab_name="Example Pathology Laboratory",
        admin_username="synthetic_keeper",
        admin_email="keeper@example.invalid",
    )
    actor = User.objects.get(username="synthetic_keeper")
    iron = create_stain(actor=actor, code="IRON", name="Synthetic iron stain", kind="special")
    update_stain(
        actor=actor,
        stain_id=iron.pk,
        expected_revision=iron.revision,
        is_active=False,
        reason="Synthetic stock change",
    )
    command("seed_demo")
    case = demo_case(16)
    block = Block.objects.get(part__case=case)
    assert list(
        Slide.objects.filter(block=block)
        .order_by("number")
        .values_list("number", "kind", "checked_at")
    ) == [(n, "initial", None) for n in (1, 2, 3)]

    actor = User.objects.get(username="demo_supervisor")
    iron.refresh_from_db()
    update_stain(
        actor=actor,
        stain_id=iron.pk,
        expected_revision=iron.revision,
        is_active=True,
        reason="Stock restored",
    )
    stain = iron if stain_choice == "planned" else Stain.objects.get(is_default=True)
    (slide,) = cut_slides(
        actor=actor, case_id=case.pk, cuts=[Cut(block.pk, 4, 1)], kind="initial", stain=stain.pk
    )
    events = AuditEvent.objects.filter(object_type="histology.slide", object_id=str(slide.pk))
    previous_events = set(events.values_list("pk", flat=True))
    command("seed_demo")
    slide.refresh_from_db()
    observed = (
        slide.cut_by.username,
        slide.stained_by.username if slide.stained_at else None,
        slide.checked_by.username if slide.checked_at else None,
        sorted(events.exclude(pk__in=previous_events).values_list("action", flat=True)),
        status(case),
    )
    assert observed == (actor.username, None, None, [], "in_histology"), observed


def test_grossing_correction_on_an_earlier_demo_keeps_pending_slides(monkeypatch):
    case, block = earlier_demonstration(monkeypatch)
    gross = Grossing.objects.get(part=block.part)
    details = {name: getattr(gross, name) for name in GROSSING_FIELDS}
    details["description"] = "Corrected synthetic description."
    correct_grossing(
        actor=User.objects.get(username="demo_pathologists_assistant"),
        case_id=case.pk,
        part_id=block.part_id,
        expected_revision=gross.revision,
        reason="Synthetic correction",
        **details,
    )
    command("seed_demo")
    observed = (Slide.objects.filter(block=block, checked_at__isnull=False).count(), status(case))
    assert observed == (0, "in_histology"), observed


def test_send_back_is_preserved():
    command("seed_demo")
    case = demo_case(16)
    send_back(
        actor=User.objects.get(username="demo_supervisor"),
        case_id=case.pk,
        reason="Review another synthetic level",
        seen_handoffs=handoffs(case.pk),
    )
    before = set(AuditEvent.objects.values_list("pk", flat=True))
    command("seed_demo")
    assert status(case) == "in_histology"
    assert set(AuditEvent.objects.values_list("pk", flat=True)) == before


def test_untouched_earlier_demo_is_left_as_it_is(monkeypatch):
    case, block = earlier_demonstration(monkeypatch)
    command("seed_demo")
    assert status(case) == "in_histology"
    assert Slide.objects.filter(block=block, checked_at__isnull=False).count() == 0


def test_visitor_grossed_block_of_the_planned_count_is_left_alone(monkeypatch):
    from histology.services import gross_part

    with monkeypatch.context() as previous:
        previous.setattr(seeding, "SEED_APPS", ("clients", "catalog", "patients", "cases"))
        command("seed_demo")
    case = demo_case(16)
    actor = User.objects.get(username="demo_supervisor")
    gross_part(
        actor=actor,
        case_id=case.pk,
        part_id=case.parts.get().pk,
        description="Visitor's synthetic grossing.",
        submission="entire",
        tissue_kept=False,
        blocks=["Visitor's block"],
    )
    # The older histology release cut the four planned slides but did not stain or check them.
    earlier_demonstration(monkeypatch)
    block = Block.objects.get(part__case=case)
    command("seed_demo")
    observed = (Slide.objects.filter(block=block, checked_at__isnull=False).count(), status(case))
    assert observed == (0, "in_histology"), observed
