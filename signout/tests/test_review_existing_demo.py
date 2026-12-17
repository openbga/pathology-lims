"""Review (PD2): upgrading an existing demonstration leaves a visitor's work on DEMO-REQ-016 as it
is: the histology seed finishes that case only while it is exactly as the seed made it. Adopted
from the reviewer's test, with the earlier seed played by the current one without its new step
(the earlier release cut DEMO-REQ-016's slides and stopped there), so the test needs no Git
history. Synthetic data only."""

import pytest

from cases.models import Case
from cases.status import with_status
from catalog.models import Stain
from core.models import AuditEvent
from histology import seed
from histology.checking import record_stained, reject_slide
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide
from signout.tests.test_review_round1_upgrade import (  # noqa: F401 - isolated_settings is autouse
    User,
    command,
    demo_case,
    isolated_settings,
)

pytestmark = pytest.mark.django_db(transaction=True)


def earlier_demonstration(monkeypatch):
    """A demonstration seeded before the case was taken to Ready for review."""
    with monkeypatch.context() as earlier:
        earlier.setattr(seed, "_seed_second_ready_case", lambda *args: None)
        command("seed_demo")
    case = demo_case(16)
    block = Block.objects.get(part__case=case)
    assert (
        list(Slide.objects.filter(block=block).values_list("checked_at", flat=True)) == [None] * 4
    )
    return case, block


def status(case):
    return with_status(Case.objects.all()).get(pk=case.pk).status


def changes_since(before):
    return sorted(
        AuditEvent.objects.filter(object_type="histology.slide")
        .exclude(pk__in=before)
        .values_list("action", flat=True)
    )


def test_upgrade_leaves_visitors_pending_level_alone(monkeypatch):
    case, block = earlier_demonstration(monkeypatch)
    (slide,) = cut_slides(
        actor=User.objects.get(username="demo_supervisor"),
        case_id=case.pk,
        cuts=[Cut(block.pk, 5, 1)],
        kind="level",
        stain=Stain.objects.get(is_default=True).pk,
    )
    before = list(AuditEvent.objects.values_list("pk", flat=True))
    command("seed_demo")
    slide.refresh_from_db()
    assert (slide.stained_at, slide.checked_at) == (None, None)
    assert changes_since(before) == [] and status(case) == "in_histology"


def test_upgrade_leaves_a_visitors_rejection_alone(monkeypatch):
    case, block = earlier_demonstration(monkeypatch)
    visitor = User.objects.get(username="demo_supervisor")
    first = Slide.objects.filter(block=block).order_by("pk").first()
    record_stained(actor=visitor, case_id=case.pk, slides=[first.pk])
    first.refresh_from_db()
    reject_slide(
        actor=visitor,
        case_id=case.pk,
        slide_id=first.pk,
        expected_revision=first.revision,
        reason="Synthetic visitor rejection.",
        to_cut_again=True,
    )
    before = list(AuditEvent.objects.values_list("pk", flat=True))
    command("seed_demo")
    assert changes_since(before) == [] and status(case) == "in_histology"
    others = Slide.objects.filter(block=block).exclude(pk=first.pk)
    assert not others.filter(stained_at__isnull=False).exists()


def test_upgrade_leaves_a_case_with_a_visitors_block_alone(monkeypatch):
    from histology.services import add_blocks

    case, block = earlier_demonstration(monkeypatch)
    visitor = User.objects.get(username="demo_pathologists_assistant")
    add_blocks(
        actor=visitor,
        case_id=case.pk,
        part_id=block.part_id,
        blocks=["Visitor's extra block"],
        first_number=Block.objects.filter(part=block.part).count() + 1,
    )
    before = list(AuditEvent.objects.values_list("pk", flat=True))
    command("seed_demo")
    assert changes_since(before) == []
    assert not Slide.objects.filter(block=block, stained_at__isnull=False).exists()


def test_a_fresh_demonstration_makes_the_case_ready_and_a_second_run_changes_nothing():
    from signout.selectors import READY, unassigned_cases

    command("seed_demo")
    case = demo_case(16)
    assert status(case) == "ready_for_review"
    reader = User.objects.get(username="demo_pathologist")
    assert unassigned_cases(reader, READY).filter(pk=case.pk).exists()
    before = list(AuditEvent.objects.values_list("pk", flat=True))
    command("seed_demo")
    assert changes_since(before) == [] and status(case) == "ready_for_review"


def test_an_untouched_earlier_demonstration_is_left_as_it_is(monkeypatch):
    """The rule (PD2, second round): the seed finishes DEMO-REQ-016 only in the run that made its
    histology. An existing demonstration keeps the case in histology until its next reset."""
    case, block = earlier_demonstration(monkeypatch)
    before = list(AuditEvent.objects.values_list("pk", flat=True))
    command("seed_demo")
    assert changes_since(before) == [] and status(case) == "in_histology"


def test_a_reset_makes_the_case_ready_again():
    command("seed_demo")
    command("reset_demo", interactive=False)
    case = demo_case(16)
    assert status(case) == "ready_for_review"
