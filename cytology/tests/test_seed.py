from decimal import Decimal
from io import StringIO
from secrets import token_hex
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.contrib.auth.management import create_permissions
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.roles import (
    RESCREEN_CYTOLOGY_CAPABILITY,
    SUPERVISE_CYTOLOGY_CAPABILITY,
    has_capability,
)
from accounts.setup import setup_lab
from cases.days import laboratory_date
from cases.models import Case
from cases.seed import (
    DEMO_CONFIRMATION,
    DEMO_NONGYN_CASE,
    DEMO_NONGYN_SOURCE,
    DEMO_RELEASE,
    DEMO_RESCREEN_CHANGED,
    DEMO_RESCREEN_WAITING,
    demo_cases,
    demo_submission,
)
from cases.selectors import open_cases
from cases.services import accession_case
from cases.status import status_of
from cases.tests.test_correction_services import correct_part
from catalog.models import GynecologyAuthority, GynecologyChoice, Stain
from catalog.services import update_stain
from core import demo
from core.management.commands.seed_demo import DEMO_LAB_NAME
from core.models import AuditEvent, Lab
from cytology import coverage
from cytology.models import (
    GynecologyHistory,
    GynecologyScreen,
    GynecologyScreenSlide,
    PartRecord,
    RescreenEnrollment,
    RescreenPolicy,
    Screening,
    ScreeningSlide,
    WorkloadDay,
    WorkloadLimit,
    WorkloadPolicy,
)
from cytology.parts import part_records
from cytology.primary import primary_state
from cytology.rescreen import rescreen_state
from cytology.screening import preparations, record_screening
from cytology.workflow import has_workflow
from cytology.workload import assess_limit, declare_day, save_policy
from cytology.workload_selectors import day_for, limits_for, missing_days
from histology.checking import reject_slide
from histology.models import Block, Grossing, Slide
from histology.status import IN_HISTOLOGY, READY_FOR_REVIEW
from intraoperative.models import Entry
from jobs.models import Notice
from labels.models import LabelIssue, LabelLayout
from reports.models import Report
from reports.tests.gynecology_helpers import before_result_flags
from signout.models import Assignment

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def demo_env(monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", token_hex(24))
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", token_hex(24))


def seed_demo():
    out = StringIO()
    call_command("seed_demo", verbosity=0, stdout=out, stderr=out)
    return out.getvalue()


def example():
    return demo_cases((DEMO_NONGYN_CASE,))[DEMO_NONGYN_CASE]


def pending_cases(actor):
    return list(open_cases(actor).filter(coverage.pending_screening()))


def workload_history():
    return [
        list(model.objects.order_by("pk").values())
        for model in (WorkloadPolicy, WorkloadLimit, WorkloadDay)
    ]


def test_fresh_workload_counts_five_primary_and_two_rescreened_slides():
    assert "Skipped" not in seed_demo()
    assert demo.is_sealed(Lab.objects.get())
    assert Case.objects.count() == Case.objects.filter(is_demonstration=True).count() == 27
    admin = User.objects.get(username="demo_admin")
    pathologist = User.objects.get(username="demo_pathologist")
    screener = User.objects.get(username="demo_cytotechnologist")
    reviewer = User.objects.get(username="demo_supervisor")
    now = timezone.now()
    today = laboratory_date(now)

    policy = WorkloadPolicy.objects.get()
    assert WorkloadLimit.objects.count() == WorkloadDay.objects.count() == 2
    assert (policy.maximum, policy.review_months) == (100, 6)
    attributed = [(policy, admin)]
    for worker in (screener, reviewer):
        limit = WorkloadLimit.objects.get(user=worker)
        hours = WorkloadDay.objects.get(user=worker)
        assert (limit.limit, limit.assessed_on) == (64, today)
        assert (hours.hours, hours.day) == (Decimal("6.00"), today)
        assert "synthetic demonstration" in hours.note
        attributed.extend(((limit, pathologist), (hours, worker)))
    for row, actor in attributed:
        assert row.sequence == 1 and row.recorded_by == actor
        assert row.audit_event.actor == actor
        assert "synthetic demonstration" in row.reason
    primary = {
        DEMO_NONGYN_CASE: "non_gynecologic",
        DEMO_CONFIRMATION: "gynecologic",
        DEMO_RELEASE: "gynecologic",
        DEMO_RESCREEN_WAITING: "gynecologic",
        DEMO_RESCREEN_CHANGED: "gynecologic",
    }
    secondary = {DEMO_RELEASE: "rescreen", DEMO_RESCREEN_CHANGED: "rescreen"}
    cases = demo_cases(primary)
    for worker, expected, remaining in ((screener, primary, 43), (reviewer, secondary, 46)):
        reading = day_for(worker, worker.pk, today, now)
        assert reading.state.slide_count == len(expected) and reading.state.allowance == 48
        assert reading.state.remaining == remaining and not missing_days(worker, now)
        assert reading.events == reading.rolling_events and len(reading.events) == len(expected)
        assert {(row.case_id, row.case_number, row.route) for row in reading.events} == {
            (cases[key].pk, cases[key].number, route) for key, route in expected.items()
        }
        assert all(row.is_demonstration and row.slide_count == 1 for row in reading.events)
    assert not limits_for(pathologist, today, due=True).rows
    assert [row.user_id for row in limits_for(pathologist, today, unassessed=True).rows] == [
        admin.pk
    ]
    assert day_for(admin, admin.pk, today, now).state.slide_count == 0


def test_reseeding_preserves_workload_corrections_and_revoked_supervision():
    seed_demo()
    admin = User.objects.get(username="demo_admin")
    reviewer = User.objects.get(username="demo_pathologist")
    screener = User.objects.get(username="demo_cytotechnologist")
    day = WorkloadDay.objects.get(user=screener).day
    reason = "Synthetic visitor correction."
    save_policy(actor=admin, maximum=90, review_months=5, expected_revision=1, reason=reason)
    assess_limit(
        actor=reviewer,
        user_id=screener.pk,
        limit=60,
        assessed_on=day,
        expected_revision=1,
        reason=reason,
    )
    declare_day(actor=screener, day=day, hours=Decimal("5.50"), expected_revision=1, reason=reason)
    reviewer.user_permissions.remove(
        reviewer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    )
    before = workload_history()
    events = AuditEvent.objects.filter(object_type__startswith="cytology.workload").order_by("pk")
    audit = list(events.values())

    seed_demo()
    reviewer.refresh_from_db()
    assert not has_capability(reviewer, SUPERVISE_CYTOLOGY_CAPABILITY)
    assert workload_history() == before
    assert list(events.values()) == audit
    with pytest.raises(PermissionDenied):
        limits_for(reviewer, day)
    with pytest.raises(PermissionDenied):
        day_for(reviewer, screener.pk, day, timezone.now())
    hours = day_for(screener, screener.pk, day, timezone.now()).declarations
    assert [entry.hours for entry in hours] == [Decimal("5.50"), Decimal("6.00")]


def test_demo_starts_with_one_case_to_screen_and_reseeding_preserves_visitor_work(client):
    seed_demo()
    case = example()
    actor = User.objects.get(username="demo_cytotechnologist")
    assert case.is_demonstration and pending_cases(actor) == [case.pk]
    assert status_of(actor, case.pk) == IN_HISTOLOGY
    (part,) = part_records(actor, case.pk)
    assert part.site_text == DEMO_NONGYN_SOURCE
    assert part.current.volume == "45.00" and part.current.volume_value == Decimal("45.00")
    assert part.current.adequacy == "Example adequacy entry for the demonstration."
    assert part.current.recorded_by_id == actor.pk
    assert PartRecord.objects.count() == 1
    assert Grossing.objects.filter(part__case=case).count() == 1
    assert Block.objects.filter(part__case=case).count() == 1
    assert Slide.objects.filter(part__case=case, checked_at__isnull=False).count() == 3

    smear, cell_block = preparations(actor, case.pk)
    assert smear.code == "A-1" and smear.current.recorded_by_id == actor.pk
    assert [slide.code for slide in smear.current.slides] == ["A-1"]
    assert smear.current.part_record_id == part.current.pk
    assert cell_block.code == "A1" and cell_block.pending and not cell_block.blocked
    assert [slide.code for slide in cell_block.slides] == ["A1-1", "A1-2"]
    assert Screening.objects.count() == 1
    assert not Assignment.objects.filter(case=case).exists()
    assert not Report.objects.filter(case=case).exists()
    assert not Notice.objects.filter(reference=case.number).exists()

    client.force_login(actor)
    assert client.get(reverse("cytology:case", args=[case.pk])).status_code == 200
    screen_url = reverse(
        "cytology:screening-action", args=[case.pk, "block", cell_block.block_id, "screen"]
    )
    assert client.get(screen_url).status_code == 200
    client.force_login(User.objects.get(username="demo_client_site"))
    assert client.get(screen_url).status_code == 403

    record_screening(
        actor=actor,
        case_id=case.pk,
        block_id=cell_block.block_id,
        evidence=cell_block.evidence,
        notes="Synthetic visitor screening entry.",
    )
    assert pending_cases(actor) == []
    assert status_of(actor, case.pk) == READY_FOR_REVIEW
    before = list(Screening.objects.order_by("pk").values())
    audit = list(AuditEvent.objects.filter(action__startswith="cytology.").values())
    seed_demo()
    assert list(Screening.objects.order_by("pk").values()) == before
    assert list(AuditEvent.objects.filter(action__startswith="cytology.").values()) == audit
    assert PartRecord.objects.count() == 1 and pending_cases(actor) == []


def test_the_seed_leaves_a_same_named_laboratory_and_account_outside_the_example():
    setup_lab(
        lab_name=DEMO_LAB_NAME,
        username="demo_cytotechnologist",
        email="fixture-owner@example.invalid",
        password=token_hex(24),
    )
    owner = User.objects.get(username="demo_cytotechnologist")
    before = owner.password
    seed_demo()
    owner.refresh_from_db()
    assert owner.password == before
    assert set(owner.groups.values_list("name", flat=True)) == {"admin"}
    assert not demo.is_sealed(Lab.objects.get())
    assert not PartRecord.objects.exists() and not Screening.objects.exists()
    assert workload_history() == [[], [], []]


@pytest.mark.parametrize("unavailable", ["stain", "source", "slide"])
def test_the_seed_skips_unavailable_or_changed_facts(monkeypatch, unavailable):
    from histology import seed as histology_seed

    histology = histology_seed.seed_records

    def altered_demo(ctx):
        case = example()
        part = case.parts.get()
        if unavailable == "stain":
            stain = Stain.objects.get(code="CK7")
            update_stain(
                actor=User.objects.get(username="demo_supervisor"),
                stain_id=stain.pk,
                expected_revision=stain.revision,
                reason="Synthetic retirement before seeding the example.",
                is_active=False,
            )
        elif unavailable == "source":
            correct_part(
                User.objects.get(username="demo_client_services"),
                case,
                part,
                site_text="Synthetic corrected source",
            )
        histology(ctx)
        if unavailable == "slide":
            slide = Slide.objects.get(part=part, block=None)
            reject_slide(
                actor=User.objects.get(username="demo_histotechnologist"),
                case_id=case.pk,
                slide_id=slide.pk,
                expected_revision=slide.revision,
                reason="Synthetic rejection before screening was seeded.",
                to_cut_again=True,
            )

    with monkeypatch.context() as changed:
        changed.setattr(histology_seed, "seed_records", altered_demo)
        seed_demo()
    case = example()
    before = list(Slide.objects.filter(part__case=case).order_by("pk").values())
    assert not PartRecord.objects.exists() and not Screening.objects.exists()
    assert not any(slide["checked_at"] for slide in before)
    seed_demo()
    assert list(Slide.objects.filter(part__case=case).order_by("pk").values()) == before
    assert not PartRecord.objects.exists() and not Screening.objects.exists()


def test_a_case_with_the_same_reference_receives_no_demonstration_work():
    seed_demo()
    original = example()
    part = original.parts.get()
    receipt = accession_case(
        actor=User.objects.get(username="demo_client_services"),
        client=original.client_id,
        patient=original.patient_id,
        case_type=original.case_type_id,
        priority=original.priority_id,
        collected_on=original.collected_on,
        received_at=original.received_at,
        received_via=original.received_via,
        submitter_reference=DEMO_NONGYN_CASE,
        parts=[
            {
                "site_text": DEMO_NONGYN_SOURCE,
                "procedure": part.procedure_id,
                "fixative": part.fixative_id,
            }
        ],
    )
    assert not receipt.is_demonstration
    seed_demo()
    assert example().pk == original.pk
    actor = User.objects.get(username="demo_cytotechnologist")
    assert pending_cases(actor) == [original.pk]
    assert not preparations(actor, receipt.pk)
    assert part_records(actor, receipt.pk)[0].current is None


@pytest.mark.django_db(transaction=True)
def test_reseed_leaves_demonstration_material_on_the_legacy_route(
    accessioner, other_clinic, patient, nongyn, routine, punch, formalin, received
):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("cytology", None)])
        old = accession_case(
            actor=accessioner,
            client=other_clinic,
            patient=patient,
            case_type=nongyn,
            priority=routine,
            collected_on=laboratory_date(received),
            received_at=received,
            received_via="courier",
            demonstration=True,
            submission_id=demo_submission(DEMO_NONGYN_CASE),
            submitter_reference=DEMO_NONGYN_CASE,
            parts=[{"site_text": DEMO_NONGYN_SOURCE, "procedure": punch, "fixative": formalin}],
        )
    finally:
        MigrationExecutor(connection).migrate(heads)

    seed_demo()
    case = example()
    assert case.pk == old.pk and not has_workflow(case.pk)
    slides = Slide.objects.filter(part__case=case).order_by("pk")
    before = list(slides.values())
    assert len(before) == 3 and not any(slide["checked_at"] for slide in before)
    seed_demo()
    assert list(slides.values()) == before and not has_workflow(case.pk)
    assert not PartRecord.objects.exists() and not Screening.objects.exists()
    assert workload_history() == [[], [], []]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("workload", [False, True], ids=["primary", "workload"])
def test_upgrading_a_sealed_demo_keeps_its_work_without_new_examples(monkeypatch, workload):
    def archive():
        models = (
            Lab,
            Case,
            GynecologyAuthority,
            GynecologyChoice,
            GynecologyHistory,
            GynecologyScreen,
            GynecologyScreenSlide,
            PartRecord,
            Screening,
            ScreeningSlide,
            LabelLayout,
            LabelIssue,
            User.groups.through,
            User.user_permissions.through,
        )
        rows = [list(model.objects.order_by("pk").values()) for model in models]
        # The seed adds the demonstration's remote sites, section codes, export target, list of
        # reportable tumors, clinical tests and their case type to a laboratory that has none.
        added = (
            "reports.remotesite",
            "reports.sectioncodes",
            "outbound.exporttarget",
            "reportable.reportablelist",
            "catalog.clinicalsection",
            "catalog.specimentype",
            "catalog.unit",
            "catalog.clinicaltest",
            "catalog.resultfield",
            "catalog.referenceinterval",
        )
        events = AuditEvent.objects.exclude(object_type__in=added).exclude(
            object_type="catalog.casetype", after__kind="clinical"
        )
        rows.append(list(events.order_by("pk").values()))
        return (rows, workload_history() if workload else None)

    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(
            [
                ("accounts", "0007_supervise_cytology"),
                ("cytology", "0007_workload" if workload else "0006_primary"),
            ]
        )
        assert Entry._meta.db_table not in connection.introspection.table_names()
        with before_result_flags(), monkeypatch.context() as previous:
            # Run every seed phase with the then-current screening services and constraints.
            previous.setattr(Entry, "objects", Entry.objects.none())
            previous.setattr("core.management.commands.seed_demo.RESCREEN_CYTOLOGY_ROLES", ())
            previous.setattr("core.management.commands.seed_demo.AUTHORIZE_DISPOSAL_ROLES", ())
            previous.setattr("core.management.commands.seed_demo.RECORD_RESULTS_ROLES", ())
            previous.setattr("core.management.commands.seed_demo.REVIEW_RESULTS_ROLES", ())
            previous.setattr("reports.seed._seed_remote_sites", lambda ctx, actor: None)
            previous.setattr("reports.seed._seed_section_codes", lambda ctx, actor: None)
            previous.setattr("catalog.seed._seed_clinical", lambda ctx, actor: None)
            previous.setattr("outbound.seed.seed_setup", lambda ctx: None)
            previous.setattr("reportable.seed.seed_setup", lambda ctx: None)
            previous.setattr("cases.seed.DEMO_SEND_OUT_CASES", {})
            previous.setattr("cytology.seed._rescreen_setup", lambda ctx, today: None)
            previous.setattr("cytology.rescreen.hold_selection", lambda: None)
            previous.setattr("cytology.rescreen.defer_selection", lambda: None)
            previous.setattr("cytology.rescreen.register_primary", lambda *args: None)
            previous.setattr(
                "cytology.rescreen.rescreen_state",
                lambda case_id: SimpleNamespace(route=primary_state(case_id).route),
            )
            if not workload:
                previous.setattr("cytology.seed._workload_example", lambda staff: None)
                previous.setattr("cytology.primary.hold_workload", lambda user_id: None)
                previous.setattr("cytology.screening.hold_workload", lambda user_id: None)
            assert "Skipped" not in seed_demo()
        assert demo.is_sealed(Lab.objects.get())
        assert Case.objects.filter(is_demonstration=True).count() == 22
        assert ScreeningSlide.objects.count() == 1 and GynecologyScreenSlide.objects.count() == 2
        assert LabelLayout.objects.filter(is_demonstration=True).count() == 3
        assert not LabelIssue.objects.exists()
        before = archive()
    finally:
        MigrationExecutor(connection).migrate(heads)
        create_permissions(apps.get_app_config("accounts"), verbosity=0)

    assert archive() == before
    seed_demo()
    assert archive() == before
    assert not Entry.objects.exists()
    assert not RescreenPolicy.objects.exists() and not RescreenEnrollment.objects.exists()
    assert not User.objects.filter(user_permissions__codename=RESCREEN_CYTOLOGY_CAPABILITY).exists()
    cases = demo_cases((DEMO_CONFIRMATION, DEMO_RELEASE))
    assert rescreen_state(cases[DEMO_CONFIRMATION].pk).route == "confirmation"
    assert rescreen_state(cases[DEMO_RELEASE].pk).stage == "setup"
    screener = User.objects.get(username="demo_cytotechnologist")
    now = timezone.now()
    reading = day_for(screener, screener.pk, laboratory_date(now), now)
    assert reading.state.slide_count == 3
    if workload:
        assert reading.state.allowance == 48 and not missing_days(screener, now)
    else:
        assert workload_history() == [[], [], []] and reading.state.maximum is None
        (missing,) = missing_days(screener, now)
        assert missing.day == laboratory_date(now) and missing.slide_count == 3
        assert missing.demonstration
