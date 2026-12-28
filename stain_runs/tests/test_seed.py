"""The demo records real run evidence and leaves one slide awaiting a repeat."""

from collections import Counter
from dataclasses import replace
from io import StringIO

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import connection

from accounts.models import User
from cases.models import Case
from cases.seed import DEMO_NONGYN_CASE, demo_cases
from cases.status import with_status
from catalog.models import Stain
from catalog.revisions import frozen, latest_revision
from catalog.services import update_stain
from core.models import AuditEvent
from custody import events
from custody.models import Action, CustodyEvent
from further_work.seed import CASE_REFERENCE as FURTHER_WORK_CASE
from histology import seed
from histology.checking import record_checked
from histology.models import Slide
from reports.models import ReportVersion
from signout.models import Assignment
from stain_runs import lot_services, selectors, services
from stain_runs.lots import current
from stain_runs.models import Attempt, Expected, Member, Outcome, Reaction, Result, Run
from stain_runs.tests.helpers import end_args, scan, start
from stations.models import Kind, Scan, Station
from tests.test_demo_seed import ADMIN_ONLY, SHARED

pytestmark = pytest.mark.django_db

READY = "DEMO-REQ-016"
REPEAT = "DEMO-REQ-015"
PASSING_STAINS = {"TRI", "RETIC", "IRON"}
FURTHER_WORK_STAINS = {"CK7", "CK20", "GMS", "AFB"}


@pytest.fixture(autouse=True)
def demo_env(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", SHARED)
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", ADMIN_ONLY)
    monkeypatch.setenv("ALLOW_DEMO_RESET", "true")


def seed_demo():
    output = StringIO()
    call_command("seed_demo", stdout=output)
    return output.getvalue()


def _actor():
    return User.objects.get(username="demo_histotechnologist")


def _statuses():
    return dict(with_status(Case.objects.all()).values_list("submitter_reference", "status"))


def _repeat_slide(case):
    return Slide.objects.get(part__case=case, block__number=1, number=2)


def test_fresh_demo_records_passing_controls_and_one_outstanding_repeat():
    assert "Skipped" not in seed_demo()
    actor = _actor()
    statuses = _statuses()
    assert {key for key, status in statuses.items() if status == "ready_for_review"} == {
        "DEMO-REQ-003",
        READY,
        "DEMO-REQ-CLIN-02",  # a clinical case (clinical.seed)
    }
    assert (
        statuses[REPEAT] == statuses["DEMO-REQ-013"] == statuses["DEMO-REQ-014"] == "in_histology"
    )
    assert set(
        Assignment.objects.values_list("case__submitter_reference", "pathologist__username")
    ) == {
        (key, "demo_pathologist")
        for key in ("DEMO-REQ-003", "DEMO-REQ-013", "DEMO-REQ-014", FURTHER_WORK_CASE)
    }
    assert not ReportVersion.objects.exists()

    cases = demo_cases([READY, REPEAT, FURTHER_WORK_CASE, DEMO_NONGYN_CASE])
    cytology = cases[DEMO_NONGYN_CASE]
    checked = Slide.objects.filter(checked_at__isnull=False)
    gynecology = demo_cases(["DEMO-REQ-021", "DEMO-REQ-022", "DEMO-REQ-023", "DEMO-REQ-024"])
    assert (
        checked.exclude(
            part__case__in=(cases[FURTHER_WORK_CASE], cytology, *gynecology.values())
        ).count()
        == 6
    )
    assert sorted(
        checked.filter(part__case__in=gynecology.values()).values_list(
            "part__case__submitter_reference", "kind"
        )
    ) == [
        ("DEMO-REQ-021", "smear"),
        ("DEMO-REQ-022", "liquid_based"),
        ("DEMO-REQ-023", "liquid_based"),
        ("DEMO-REQ-024", "smear"),
    ]
    assert checked.filter(part__case=cases[FURTHER_WORK_CASE]).count() == 6
    assert checked.filter(part__case=cytology).count() == 3 and checked.count() == 19
    repeat = _repeat_slide(cases[REPEAT])
    members = Member.objects.select_related(
        "expected__run__stain_revision", "expected__run__result", "attempt__scan__custody", "slide"
    )
    assert members.exclude(expected__case=cytology).count() == 8
    assert members.count() == Attempt.objects.count() == Expected.objects.count() == 9
    history = {}
    for member in members:
        run = member.expected.run
        slide = member.slide
        reading = member.attempt.scan
        stain = frozen(run.stain_revision)
        assert stain.needs_control and stain.sequence == 1
        assert run.stain_revision_id == slide.stain_revision_id
        assert run.checksum == run.stain_revision.data_sha256 and run.expected_count == 1
        assert (
            run.actor_id
            == run.result.actor_id
            == reading.actor_id
            == slide.stained_by_id
            == actor.pk
        )
        assert run.started_at <= reading.scanned_at <= run.result.ended_at
        assert reading.station == Station.STAINING and reading.outcome == "matched"
        assert (reading.case_id, reading.source_id) == (member.expected.case_id, slide.pk)
        assert (reading.custody.action, reading.custody.item_id) == (Action.VERIFIED, slide.pk)
        assert run.result.control_reference == f"DEMO-CTRL-{stain.code}-01"
        history[member.expected.case_id, stain.code] = run.result.outcome
        if slide.pk == repeat.pk:
            assert run.stainer == "Demo stainer B" and run.fluorescent is None
            assert run.result.reaction == ""
            assert run.result.positive == Reaction.UNACCEPTABLE
            assert run.result.negative == Reaction.ACCEPTABLE and slide.checked_at is None
        else:
            assert run.stainer == "Demo stainer A"
            if stain.code in {"CK7", "CK20"}:
                assert run.fluorescent is None and run.result.reaction == ""
                assert run.result.positive == run.result.negative == Reaction.ACCEPTABLE
            else:
                assert run.fluorescent is False and run.result.reaction == Reaction.ACCEPTABLE
                assert run.result.positive == run.result.negative == ""
            assert run.result.ended_at <= slide.checked_at and slide.checked_by_id == actor.pk
    assert history == {
        **dict.fromkeys(((cases[READY].pk, code) for code in PASSING_STAINS), Outcome.ACCEPTABLE),
        **dict.fromkeys(
            ((cases[FURTHER_WORK_CASE].pk, code) for code in FURTHER_WORK_STAINS),
            Outcome.ACCEPTABLE,
        ),
        (cytology.pk, "CK7"): Outcome.ACCEPTABLE,
        (cases[REPEAT].pk, "KI67"): Outcome.UNACCEPTABLE,
    }
    assert Counter(
        AuditEvent.objects.filter(actor=actor, action__startswith="stain_runs.").values_list(
            "action", flat=True
        )
    ) == {
        action: 9
        for action in (services.STARTED, services.ATTEMPTED, services.COUNTED, services.ENDED)
    } | {lot_services.RECORDED: 13}
    # One detection kit lot leads to every antibody run.
    assert current().filter(lot_number="DEMO-LOT-DETECT-01").count() == 4
    (row,) = selectors.to_repeat(actor)
    assert row["pk"] == repeat.pk and row["is_demonstration"]
    assert row["identifier"] == f"{cases[REPEAT].number}-A1-2"
    assert selectors.to_repeat(User.objects.get(username="demo_supervisor")).get() == row
    for username in ("demo_pathologist", "demo_client_site"):
        with pytest.raises(PermissionDenied):
            selectors.to_repeat(User.objects.get(username=username))
    with pytest.raises(ValidationError, match="control was not acceptable"):
        record_checked(actor=actor, case_id=cases[REPEAT].pk, slides=[repeat.pk])


def test_reseed_preserves_a_visitor_repeat_and_check_then_reset_restores_the_example():
    seed_demo()
    cutter = _actor()
    cases = demo_cases([READY, REPEAT])
    case = cases[REPEAT]
    slide = _repeat_slide(case)
    failed_run = selectors.to_repeat(cutter).get()["run_id"]
    visitor = User.objects.get(username="demo_supervisor")
    run = start(visitor, slide)
    scan(visitor, run, slide)
    services.end(
        **end_args(
            visitor,
            run,
            control_reference="DEMO-VISITOR-CONTROL",
            positive=Reaction.ACCEPTABLE,
            negative=Reaction.ACCEPTABLE,
        )
    )
    record_checked(actor=visitor, case_id=case.pk, slides=[slide.pk])
    assert not selectors.to_repeat(cutter).exists()
    observed = {
        model: list(model.objects.order_by("pk").values())
        for model in (Run, Expected, Attempt, Member, Result, Scan, CustodyEvent, Slide)
    }
    assert "Skipped" not in seed_demo()
    assert not selectors.to_repeat(cutter).exists()
    for model, rows in observed.items():
        assert list(model.objects.order_by("pk").values()) == rows
    assert [
        visit.run_id for visit in selectors.case_controls(cutter, case.pk)[slide.pk].history
    ] == [
        run,
        failed_run,
    ]

    call_command("reset_demo", interactive=False, verbosity=0)
    new_cutter = _actor()
    case = demo_cases([REPEAT])[REPEAT]
    (row,) = selectors.to_repeat(new_cutter)
    assert row["pk"] == _repeat_slide(case).pk and row["control_reference"] == "DEMO-CTRL-KI67-01"
    assert Result.objects.count() == 9
    assert (
        Result.objects.filter(
            run__roster__case=demo_cases((DEMO_NONGYN_CASE,))[DEMO_NONGYN_CASE]
        ).count()
        == 1
    )
    assert not Result.objects.filter(control_reference="DEMO-VISITOR-CONTROL").exists()
    assert _statuses()[READY] == "ready_for_review"


def test_seed_uses_the_cut_revision_after_a_catalog_edit(monkeypatch):
    original = seed._seed_second_ready_case

    def revise_before_finishing(ctx, case, made):
        stain = Stain.objects.get(code="TRI")
        update_stain(
            actor=User.objects.get(username="demo_supervisor"),
            stain_id=stain.pk,
            expected_revision=stain.revision,
            reason="Synthetic catalog change.",
            needs_control=False,
        )
        original(ctx, case, made)

    monkeypatch.setattr(seed, "_seed_second_ready_case", revise_before_finishing)
    assert "Skipped" not in seed_demo()
    run = Run.objects.get(stain_revision__stain__code="TRI")
    current = latest_revision(run.stain_revision.stain)
    assert not frozen(current).needs_control and current.sequence == 2
    assert run.stain_revision_id == run.roster.get().slide.stain_revision_id != current.pk
    assert run.result.outcome == Outcome.ACCEPTABLE and _statuses()[READY] == "ready_for_review"


def test_clock_refusal_leaves_no_partial_ready_run_and_keeps_the_separate_repeat(monkeypatch):
    original = events.position

    def position(case_id, kind, item_id):
        here = original(case_id, kind, item_id)
        if (
            kind == Kind.SLIDE
            and Slide.objects.filter(pk=item_id, stain_revision__stain__code="RETIC").exists()
        ):
            # Use this transaction's first instant. Custody can accept it, but it predates
            # the run and the stain-run trigger rejects that observation.
            with connection.cursor() as cursor:
                cursor.execute("SELECT transaction_timestamp()")
                earlier = cursor.fetchone()[0]
            assert Result.objects.filter(run__stain_revision__stain__code="TRI").exists()
            return replace(here, occurred_at=earlier)
        return here

    with monkeypatch.context() as patch:
        patch.setattr(events, "position", position)
        assert "Skipped the demonstration case made ready for review" in seed_demo()
    (run,) = Run.objects.exclude(stain_revision__stain__code__in=FURTHER_WORK_STAINS)
    assert run.result.outcome == Outcome.UNACCEPTABLE
    assert (
        set(
            Run.objects.filter(result__outcome=Outcome.ACCEPTABLE).values_list(
                "stain_revision__stain__code", flat=True
            )
        )
        == FURTHER_WORK_STAINS
    )
    assert len(list(selectors.to_repeat(_actor()))) == 1
    case = demo_cases([READY])[READY]
    assert not Scan.objects.filter(case=case, station=Station.STAINING).exists()
    assert not CustodyEvent.objects.filter(case_id=case.pk, kind=Kind.SLIDE).exists()
    assert not Slide.objects.filter(part__case=case, stained_at__isnull=False).exists()
    assert _statuses()[READY] == "in_histology"
    assert "Skipped" not in seed_demo()
    assert Run.objects.count() == 6 and _statuses()[READY] == "in_histology"
