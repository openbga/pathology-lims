import pytest

from accounts.models import User
from cases.models import Case
from cases.seed import demo_cases
from cases.status import status_of, with_status
from catalog.selectors import current_revision, default_stain
from core import demo, seeding
from core.management.commands.seed_demo import DEMO_LAB_NAME
from core.models import AuditEvent, Lab
from further_work import selectors, services
from further_work.models import Event, EventKind, Kind, Order
from further_work.queues import bench_orders, my_waiting
from further_work.seed import CASE_REFERENCE
from further_work.status import FURTHER_WORK, outstanding
from histology.checking import record_checked, record_stained
from histology.microtomy import Cut, cut_slides
from histology.models import Block, Slide, SlideKind
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from reports.models import ReportVersion
from reports.tests.test_concurrency import race
from signout.models import Assignment
from signout.services import take_case
from signout.tests.test_review_round1_upgrade import command, isolated_settings  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def example_case():
    return demo_cases((CASE_REFERENCE,))[CASE_REFERENCE]


def snapshot():
    models = (Case, Assignment, Slide, Order, Event, AuditEvent)
    return {model: list(model.objects.order_by("pk").values()) for model in models}


def test_seed_provides_attributed_unsigned_work_once_and_the_bench_can_finish_it():
    assert "Skipped" not in command("seed_demo")
    case = example_case()
    pathologist = User.objects.get(username="demo_pathologist")
    cutter = User.objects.get(username="demo_histotechnologist")
    supervisor = User.objects.get(username="demo_supervisor")
    assert demo.is_sealed(Lab.objects.get()) and case.is_demonstration
    assert not ReportVersion.objects.exists()
    assert status_of(pathologist, demo_cases(("DEMO-REQ-003",))["DEMO-REQ-003"]) == READY_FOR_REVIEW
    assignment = Assignment.objects.get(case=case, pathologist=pathologist, assigned_by=pathologist)
    done, waiting = Order.objects.order_by("sequence")
    assert [
        (order.case_id, order.ordered_by_id, order.assignment_id, order.target_id)
        for order in (done, waiting)
    ] == [(case.pk, pathologist.pk, assignment.pk, None)] * 2
    assert done.kind == Kind.UNSTAINED and waiting.kind == Kind.LEVEL
    assert done.stain_revision is None and waiting.stain_revision == current_revision(
        default_stain()
    )
    assert done.block.number == 1 and waiting.block.number == 2
    output, completed = done.events.order_by("sequence")
    assert output.kind == EventKind.OUTPUT and completed.kind == EventKind.COMPLETED
    assert output.actor_id == completed.actor_id == cutter.pk
    assert output.slide_id == completed.slide_id
    assert output.slide.kind == SlideKind.UNSTAINED and output.slide.block_id == done.block_id
    assert not waiting.events.exists()
    assert set(
        AuditEvent.objects.filter(
            object_type__in=("further_work.order", "further_work.event")
        ).values_list("object_type", "object_id", "action", "actor_id")
    ) == {
        ("further_work.order", str(done.pk), "further_work.ordered", pathologist.pk),
        ("further_work.order", str(waiting.pk), "further_work.ordered", pathologist.pk),
        ("further_work.event", str(output.pk), "further_work.output", cutter.pk),
        ("further_work.event", str(completed.pk), "further_work.completed", cutter.pk),
    }
    assert my_waiting(pathologist).get() == waiting
    assert bench_orders(cutter).get() == waiting
    assert status_of(supervisor, case) == FURTHER_WORK
    assert with_status(Case.objects.all()).get(status=FURTHER_WORK).pk == case.pk

    before = snapshot()
    assert "Skipped" not in command("seed_demo")
    assert snapshot() == before

    first = selectors.detail(cutter, case.pk, waiting.pk).tokens["produce"]
    second = selectors.detail(cutter, case.pk, waiting.pk).tokens["produce"]
    started = race(
        [
            lambda: services.produce(
                actor=cutter, case_id=case.pk, order_id=waiting.pk, token=first
            ),
            lambda: services.produce(
                actor=cutter, case_id=case.pk, order_id=waiting.pk, token=second
            ),
        ]
    )
    assert sorted(outcome for outcome, _ in started) == ["ok", "refused"]
    slide_id = waiting.events.get(kind=EventKind.OUTPUT).slide_id
    assert status_of(pathologist, case) == FURTHER_WORK
    record_stained(actor=cutter, case_id=case.pk, slides=[slide_id])
    record_checked(actor=cutter, case_id=case.pk, slides=[slide_id])
    assert waiting.events.get(kind=EventKind.COMPLETED).slide_id == slide_id
    assert not outstanding().exists()
    assert status_of(pathologist, case) == READY_FOR_REVIEW


def test_reseed_preserves_existing_demo_work_and_reset_creates_the_example(monkeypatch):
    with monkeypatch.context() as previous:
        previous.setattr(
            seeding, "SEED_APPS", tuple(app for app in seeding.SEED_APPS if app != "further_work")
        )
        command("seed_demo")
    case = example_case()
    pathologist = User.objects.get(username="demo_pathologist")
    take_case(actor=pathologist, case_id=case.pk, seen=None)
    cut_slides(
        actor=User.objects.get(username="demo_supervisor"),
        case_id=case.pk,
        cuts=[Cut(Block.objects.get(part__case=case, number=2).pk, 1, 1)],
        kind=SlideKind.LEVEL,
        stain=default_stain().pk,
    )
    before = snapshot()
    command("seed_demo")
    assert snapshot() == before
    assert status_of(pathologist, case) == IN_HISTOLOGY
    assert not Order.objects.exists()
    assert demo.is_sealed(Lab.objects.get())

    command("reset_demo", interactive=False)
    assert status_of(User.objects.get(username="demo_pathologist"), example_case()) == FURTHER_WORK
    assert outstanding().get().case_id == example_case().pk
    assert Order.objects.count() == 2
    assert not ReportVersion.objects.exists()
    assert demo.is_sealed(Lab.objects.get())


def test_unsealed_lab_with_the_demo_name_gets_no_further_work_example():
    command(
        "setup_lab",
        lab_name=DEMO_LAB_NAME,
        admin_username="example_keeper",
        admin_email="keeper@example.invalid",
    )
    command("seed_demo")
    assert not demo.is_sealed(Lab.objects.get())
    assert not Order.objects.exists()
    assert status_of(User.objects.get(username="demo_pathologist"), example_case()) == IN_HISTOLOGY
