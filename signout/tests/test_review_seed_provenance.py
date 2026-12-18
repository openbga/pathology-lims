"""Review (PD2 third round, PD6): the histology seed finishes DEMO-REQ-016 only if the case had no
histology at all when the run began, and a seed that cannot cut slides says so and carries on.
Adopted from the reviewer's test_review_seed_provenance.py, without the tests that load an earlier
seed from Git history (a test in the suite cannot depend on it; they stay as the review's proof).
Synthetic data only."""

import pytest
from django.contrib.auth.models import Group

from accounts.tests.conftest import PASSWORD
from cases.seed import DEMO_OUTSIDE_MIXED
from catalog.models import Stain
from histology.checking import record_checked, record_stained
from histology.microtomy import prepare_from_part
from histology.models import Grossing, Slide, SlideKind
from signout.tests import test_review_existing_demo as visitor
from signout.tests.test_review_round1_upgrade import (  # noqa: F401 - isolated_settings is autouse
    User,
    command,
    demo_case,
    isolated_settings,
)

pytestmark = pytest.mark.django_db(transaction=True)


def configured_demo():
    command(
        "setup_lab",
        lab_name="Example Pathology Laboratory",
        admin_username="example_keeper",
        admin_email="keeper@example.invalid",
    )


def inactive_demo_account(role):
    account = User.objects.create_user(
        f"demo_{role}", f"{role}@example.invalid", PASSWORD, is_active=False
    )
    account.groups.add(Group.objects.get_or_create(name=role)[0])
    return account


def test_unavailable_cutter_skips_slides_without_losing_the_seed():
    """PD6: with no active demo histotechnologist the seed grosses, says it skipped the slides,
    and finishes; nothing raises."""
    configured_demo()
    inactive_demo_account("histotechnologist")
    output = command("seed_demo")
    assert "Skipped the demonstration slides: no active demo_histotechnologist" in output
    assert Grossing.objects.filter(part__case=demo_case(16)).exists()
    # The two slides received at intake need no local cutter.
    received = (DEMO_OUTSIDE_MIXED, SlideKind.RECEIVED, None, None)
    assert list(
        Slide.objects.values_list("part__case__submitter_reference", "kind", "cut_at", "cut_by_id")
    ) == [received, received]


def test_existing_part_preparation_excludes_case_from_the_new_finishing_step():
    """PD2: a case that had any histology before the run (here a visitor's touch preparation,
    stained and checked) is not finished, even when this run grosses it and cuts its plan."""
    configured_demo()
    assistant = inactive_demo_account("pathologists_assistant")
    command("seed_demo")
    case = demo_case(16)
    assert not Grossing.objects.filter(part__case=case).exists()
    actor = User.objects.get(username="demo_supervisor")
    (prep,) = prepare_from_part(
        actor=actor,
        case_id=case.pk,
        part_id=case.parts.get().pk,
        first=1,
        count=1,
        kind="touch",
        stain=Stain.objects.get(is_default=True).pk,
    )
    record_stained(actor=actor, case_id=case.pk, slides=[prep.pk])
    record_checked(actor=actor, case_id=case.pk, slides=[prep.pk])
    original_prep = Slide.objects.values().get(pk=prep.pk)
    assistant.is_active = True
    assistant.save(update_fields=["is_active"])
    command("seed_demo")
    assert Slide.objects.values().get(pk=prep.pk) == original_prep
    new_slides = Slide.objects.filter(part__case=case, block__isnull=False)
    assert new_slides.count() == 4
    observed = (
        new_slides.filter(stained_at__isnull=False).count(),
        new_slides.filter(checked_at__isnull=False).count(),
        visitor.status(case),
    )
    assert observed == (0, 0, "in_histology"), observed
