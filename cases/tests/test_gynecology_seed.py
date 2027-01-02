"""Synthetic gynecologic history is recorded with the demonstration accession."""

from io import StringIO

import pytest
from django.apps import apps
from django.contrib.auth.management import create_permissions
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts.models import User
from accounts.roles import (
    RESCREEN_CYTOLOGY_CAPABILITY,
    SUPERVISE_CYTOLOGY_CAPABILITY,
    has_capability,
)
from billing.seed import RULES
from cases.models import Case
from cases.seed import (
    DEMO_CONFIRMATION,
    DEMO_RELEASE,
    DEMO_RESCREEN_CHANGED,
    DEMO_RESCREEN_WAITING,
    demo_cases,
)
from cases.tests.conftest import PASSWORD
from catalog import services as catalog_services
from catalog.gynecology import authority_for, create_choice, decide_authority, update_choice
from catalog.models import (
    CaseKind,
    GynecologyAuthority,
    GynecologyChoice,
    GynecologyChoiceRevision,
    ReportTemplate,
    ReportTemplateRevision,
)
from clinical.tests.upgrades import before_clinical_results
from core import demo
from core.models import Announcement, AuditEvent, Lab, SignOff
from cytology.correlation import record_review
from cytology.correlation_selectors import correlation_rows
from cytology.correlation_selectors import review as correlation_review
from cytology.gynecology import history_for_case, record_history
from cytology.models import (
    CorrelationKind,
    CorrelationReview,
    GynecologyHistory,
    GynecologyScreen,
    GynecologyWorkflow,
    RescreenDecision,
    RescreenDraw,
    RescreenEnrollment,
    RescreenMark,
    RescreenPolicy,
    RescreenResult,
    Screening,
    WorkloadDay,
    WorkloadLimit,
    WorkloadPolicy,
)
from cytology.primary import review
from cytology.queues import screening_cases
from cytology.rescreen import rescreen_state, set_rescreen_policy
from cytology.tests.rescreen_helpers import decide
from histology.models import Slide
from histology.seed import CONTROL_REPEAT_CASE, finish_demo_slides
from intraoperative.models import Entry
from jobs.models import Notice
from reports.models import AmendmentCategory, GynecologyRelease, Report, ReportFile, ReportVersion
from reports.selectors import preview_gynecology
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import sign
from reports.tests.gynecology_helpers import before_result_flags, issue
from reports.tests.test_review_round1_storage import archive, migrate, restore_release
from signout.diagnosis import save_diagnosis
from signout.models import Assignment
from signout.services import take_case

pytestmark = pytest.mark.django_db
EXAMPLE = "DEMO-REQ-006"
SCREENED = (DEMO_CONFIRMATION, DEMO_RELEASE, DEMO_RESCREEN_WAITING, DEMO_RESCREEN_CHANGED)
RESCREEN_MODELS = (
    RescreenPolicy,
    RescreenEnrollment,
    RescreenDraw,
    RescreenMark,
    RescreenResult,
    RescreenDecision,
)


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
    assert Case.objects.count() == Case.objects.filter(is_demonstration=True).count() == 27
    assert set(GynecologyWorkflow.objects.values_list("case__submitter_reference", flat=True)) == {
        EXAMPLE,
        *SCREENED,
    }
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

    event = AuditEvent.objects.get(action="cytology.gynecology_recorded", object_id=str(entry.pk))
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
    assert [event["action"] for event in before] == ["cytology.gynecology_recorded"] * 5 + [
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
    assert list(events.values_list("action", flat=True)) == ["cytology.gynecology_recorded"] * 5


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
    assert not GynecologyChoice.objects.exists() and not GynecologyAuthority.objects.exists()
    assert not any(model.objects.exists() for model in RESCREEN_MODELS)
    assert not User.objects.filter(user_permissions__codename=RESCREEN_CYTOLOGY_CAPABILITY).exists()
    assert not demo.is_sealed(Lab.objects.get())


def check_queues():
    screener = User.objects.get(username="demo_cytotechnologist")
    reviewer = User.objects.get(username="demo_pathologist")
    keeper = User.objects.get(username="demo_supervisor")
    assert demo.is_sealed(Lab.objects.get())
    assert has_capability(reviewer, SUPERVISE_CYTOLOGY_CAPABILITY)
    decision = GynecologyAuthority.objects.get()
    assert decision.user == screener and decision.created_by == keeper and decision.granted
    assert set(
        GynecologyChoice.objects.values_list(
            "kind", "wording", "is_negative", "allow_release", "requires_correlation"
        )
    ) == {
        ("adequacy", "Demo adequacy A", False, False, False),
        ("interpretation", "Demo category I", False, False, True),
        ("interpretation", "Demo category II", True, True, False),
    }
    assert list(
        GynecologyChoiceRevision.objects.filter(requires_correlation=True).values_list(
            "code", "sequence"
        )
    ) == [("DEMO-I", 1)]
    cases = demo_cases((EXAMPLE, *SCREENED))
    assert list(screening_cases(screener, "gynecology")) == [cases[EXAMPLE].pk]
    assert not review(screener, cases[EXAMPLE].pk).history
    assert not Assignment.objects.filter(case__in=cases.values()).exists()
    for key, actor, queue in (
        (DEMO_CONFIRMATION, reviewer, "confirmation"),
        (DEMO_RELEASE, screener, "direct"),
    ):
        case = cases[key]
        assert list(screening_cases(actor, queue)) == [case.pk]
        reading = review(actor, case.pk)
        assert reading.route == queue and not reading.reasons
        assert reading.current.recorded_by_id == screener.pk
        assert reading.current.number == 1 and reading.current.parts[0].slides[0].checked
    assert not SignOff.objects.exists() and not Report.objects.exists()
    assert not GynecologyRelease.objects.exists() and not Notice.objects.exists()
    assert not CorrelationReview.objects.exists()
    assert not correlation_rows(reviewer, "all").exists()


def check_rescreens():
    admin = User.objects.get(username="demo_admin")
    reviewer = User.objects.get(username="demo_supervisor")
    screener = User.objects.get(username="demo_cytotechnologist")
    assert list(
        User.objects.filter(user_permissions__codename=RESCREEN_CYTOLOGY_CAPABILITY).values_list(
            "username", flat=True
        )
    ) == [reviewer.username]
    assert list(
        User.objects.filter(user_permissions__codename=SUPERVISE_CYTOLOGY_CAPABILITY).values_list(
            "username", flat=True
        )
    ) == ["demo_pathologist"]
    policy = RescreenPolicy.objects.get()
    assert (policy.percent, policy.sequence, policy.recorded_by) == (10, 1, admin)
    assert policy.audit_event.actor == admin
    cases = demo_cases(SCREENED)
    selected = {cases[key].pk for key in SCREENED if key != DEMO_CONFIRMATION}
    marked = {cases[DEMO_RESCREEN_WAITING].pk, cases[DEMO_RESCREEN_CHANGED].pk}
    marks = RescreenMark.objects.all()
    assert set(marks.values_list("case_id", flat=True)) == marked
    for mark in marks:
        assert mark.recorded_by == mark.audit_event.actor == screener
    enrollments = {row.case_id: row for row in RescreenEnrollment.objects.all()}
    assert set(enrollments) == selected
    draw = RescreenDraw.objects.get()
    assert (draw.members, draw.quota, draw.recorded_by) == (3, 1, reviewer)
    assert set(draw.mandatory) == {enrollments[case_id].pk for case_id in marked}
    assert set(draw.winners + draw.mandatory + draw.replacements) == {
        row.pk for row in enrollments.values()
    }
    results = {row.case_id: row for row in RescreenResult.objects.all()}
    assert set(results) == {cases[DEMO_RELEASE].pk, cases[DEMO_RESCREEN_CHANGED].pk}
    for key, stage, changed in (
        (DEMO_RELEASE, "clear", False),
        (DEMO_RESCREEN_WAITING, "waiting", None),
        (DEMO_RESCREEN_CHANGED, "changed", True),
    ):
        case_id = cases[key].pk
        state = rescreen_state(case_id)
        assert state.stage == stage and state.selected_at is not None
        assert state.primary_author_id == state.enrolled_by_id == screener.pk
        if changed is None:
            assert state.result_id is None
            continue
        result = results[case_id]
        assert result.recorded_by == reviewer and result.audit_event.actor == reviewer
        assert result.primary_id == state.primary_id and result.pk == state.result_id
        assert (result.interpretation_id != result.primary.interpretation_id) == changed
    assert not RescreenDecision.objects.exists()


def test_fresh_screening_examples_can_be_reviewed_without_signing():
    seed_example()
    check_queues()
    check_rescreens()
    cases = demo_cases((DEMO_CONFIRMATION, DEMO_RELEASE))
    reviewer = User.objects.get(username="demo_pathologist")
    screener = User.objects.get(username="demo_cytotechnologist")
    confirmation = cases[DEMO_CONFIRMATION]
    with pytest.raises(PermissionDenied):
        preview_gynecology(reviewer, confirmation.pk)
    take_case(actor=reviewer, case_id=confirmation.pk, seen=None)
    for actor, case, route in (
        (reviewer, confirmation, "confirmation"),
        (screener, cases[DEMO_RELEASE], "direct"),
    ):
        preview = preview_gynecology(actor, case.pk)
        assert not preview.blockers and preview.seen and not preview.revealed
        assert preview.content["gynecology"]["route"] == route
    assert not SignOff.objects.exists() and not Report.objects.exists()
    assert not Notice.objects.exists()


def test_issuing_both_demonstration_originals_preserves_their_rescreen_links_on_reseed():
    seed_example()
    cases = demo_cases((DEMO_CONFIRMATION, DEMO_RELEASE))
    pathologist = User.objects.get(username="demo_pathologist")
    screener = User.objects.get(username="demo_cytotechnologist")
    confirmation, direct = cases[DEMO_CONFIRMATION], cases[DEMO_RELEASE]
    take_case(actor=pathologist, case_id=confirmation.pk, seen=None)
    confirmed = issue(pathologist, confirmation, password=PASSWORD)
    released = issue(screener, direct, password=PASSWORD)
    assert confirmed.number == f"{confirmation.number}-R1"
    assert released.number == f"{direct.number}-R1"
    links = GynecologyRelease.objects.order_by("case_id")
    by_case = {row.case_id: row for row in links}
    assert by_case[confirmation.pk].route == "confirmation"
    assert by_case[confirmation.pk].result_id is None
    assert by_case[direct.pk].route == "direct"
    assert by_case[direct.pk].result_id == RescreenResult.objects.get(case=direct).pk
    before = list(links.values())
    versions = ReportVersion.objects.filter(pk__in=(confirmed.pk, released.pk)).order_by("pk")
    frozen = list(versions.values())
    assert len(frozen) == 2
    command("seed_demo")
    assert list(links.values()) == before
    assert list(versions.values()) == frozen


def _issue_changed_example(pathologist, case):
    decision = decide(pathologist, case)
    take_case(actor=pathologist, case_id=case.pk, seen=None)
    issued = issue(pathologist, case, password=PASSWORD)
    release = GynecologyRelease.objects.get(case_id=case.pk)
    assert release.route == "confirmation" and release.decision_id == decision.pk
    assert release.effective_interpretation.code == "DEMO-I"
    return issued


def test_issued_demo_correlation_adds_the_prior_and_later_surgical_candidate(synthetic_pdf):
    seed_example()
    cases = demo_cases((DEMO_RELEASE, DEMO_RESCREEN_CHANGED, CONTROL_REPEAT_CASE))
    prior_case = cases[DEMO_RELEASE]
    trigger_case = cases[DEMO_RESCREEN_CHANGED]
    surgery = cases[CONTROL_REPEAT_CASE]
    assert prior_case.patient_id == trigger_case.patient_id == surgery.patient_id
    assert surgery.case_type.kind == CaseKind.SURGICAL
    assert surgery.client_id != trigger_case.client_id
    assert not ReportVersion.objects.exists()

    screener = User.objects.get(username="demo_cytotechnologist")
    pathologist = User.objects.get(username="demo_pathologist")
    prior = issue(screener, prior_case, password=PASSWORD)
    assert not correlation_rows(pathologist, "all").exists()
    trigger = _issue_changed_example(pathologist, trigger_case)
    assert list(correlation_rows(pathologist, "all").values_list("trigger_id", flat=True)) == [
        trigger.pk
    ]
    rows = correlation_rows(pathologist)
    assert list(rows.values_list("trigger_id", "peer_id", "kind", "is_demonstration")) == [
        (trigger.pk, prior.pk, CorrelationKind.LOOKBACK, True)
    ]

    histotech = User.objects.get(username="demo_histotechnologist")
    slides = Slide.objects.filter(part__case=surgery).select_related("stain_revision")
    finish_demo_slides(histotech, surgery.pk, slides)
    take_case(actor=pathologist, case_id=surgery.pk, seen=None)
    save_diagnosis(
        actor=pathologist,
        case_id=surgery.pk,
        parts=list(surgery.parts.values_list("pk", flat=True)),
        text="Synthetic surgical finding for the demonstration.",
    )
    histology = sign(pathologist, surgery, password=PASSWORD)
    assert histology.signed_at > trigger.signed_at
    assert set(rows.values_list("trigger_id", "peer_id", "kind", "is_demonstration")) == {
        (trigger.pk, prior.pk, CorrelationKind.LOOKBACK, True),
        (trigger.pk, histology.pk, CorrelationKind.HISTOLOGY, True),
    }

    reading = correlation_review(pathologist, trigger.pk, prior.pk)
    category = AmendmentCategory.objects.get(code="DEMO-DIAGNOSIS", is_active=True)
    recorded = record_review(
        actor=pathologist,
        trigger_id=trigger.pk,
        peer_id=prior.pk,
        evidence=reading.evidence,
        outcome="minor",
        cause="Synthetic review note for the demonstration.",
        affects_care=True,
        category_id=category.pk,
        category_revision=category.revision,
        amendment_reason="Synthetic correction for the demonstration.",
    )
    assert recorded.draft.target_id == prior.pk
    assert list(rows.values_list("peer_id", flat=True)) == [histology.pk]
    assert ReportVersion.objects.count() == 3


def test_rerun_preserves_withdrawals_and_catalog_changes_until_reset():
    seed_example()
    screener = User.objects.get(username="demo_cytotechnologist")
    keeper = User.objects.get(username="demo_supervisor")
    reviewer = User.objects.get(username="demo_pathologist")
    withdrawal = decide_authority(
        actor=keeper,
        user_id=screener.pk,
        expected_revision=1,
        granted=False,
        reason="Synthetic withdrawal.",
    )
    reviewer.user_permissions.remove(
        reviewer.user_permissions.get(codename=SUPERVISE_CYTOLOGY_CAPABILITY)
    )
    keeper.user_permissions.remove(
        keeper.user_permissions.get(codename=RESCREEN_CYTOLOGY_CAPABILITY)
    )
    set_rescreen_policy(
        actor=User.objects.get(username="demo_admin"),
        percent=20,
        expected_revision=1,
        reason="Synthetic selection policy revision.",
    )
    category = GynecologyChoice.objects.get(allow_release=True)
    update_choice(
        actor=keeper,
        choice_id=category.pk,
        expected_revision=1,
        is_active=False,
        reason="Synthetic retirement.",
    )
    before = list(GynecologyScreen.objects.order_by("pk").values())
    recorded = [list(model.objects.order_by("pk").values()) for model in RESCREEN_MODELS]
    command("seed_demo")
    with pytest.raises(CommandError, match="REFUSING TO PUBLISH") as error:
        command("seed_demo", announce_accounts=True)
    assert all(user.username in str(error.value) for user in (screener, reviewer, keeper))
    assert not Announcement.objects.exists()
    category.refresh_from_db()
    assert category.revision == 2 and not category.is_active
    assert authority_for(screener.pk) == withdrawal
    assert not has_capability(User.objects.get(pk=reviewer.pk), SUPERVISE_CYTOLOGY_CAPABILITY)
    assert not has_capability(User.objects.get(pk=keeper.pk), RESCREEN_CYTOLOGY_CAPABILITY)
    assert not screening_cases(screener, "direct").exists()
    assert list(GynecologyScreen.objects.order_by("pk").values()) == before
    assert [list(model.objects.order_by("pk").values()) for model in RESCREEN_MODELS] == recorded
    command("reset_demo", interactive=False, announce_accounts=True)
    check_queues()
    check_rescreens()
    assert Announcement.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_upgrading_a_sealed_rescreen_demo_preserves_grants_choices_and_signed_history(
    monkeypatch, synthetic_pdf
):
    snapshot = catalog_services.snapshot
    later_fields = {"requires_correlation", "is_unsatisfactory"}

    def legacy_snapshot(obj):
        values = snapshot(obj)
        if isinstance(obj, GynecologyChoice):
            for field in later_fields:
                values.pop(field)
        return values

    def legacy_choice(*, requires_correlation=False, **fields):
        return create_choice(**fields)

    with monkeypatch.context() as previous:
        previous.setattr("catalog.seed._seed_report_template", lambda *args: None)
        previous.setattr("catalog.seed._seed_clinical", lambda *args: None)
        # Billing, outage receipts, export targets, reportable tumors and the late send-out are
        # later than the release this demonstration comes from.
        previous.setattr("cases.seed.DEMO_SEND_OUT_CASES", {})
        previous.setattr("billing.seed.seed_setup", lambda ctx: None)
        previous.setattr("outbound.seed.seed_setup", lambda ctx: None)
        previous.setattr("reportable.seed.seed_setup", lambda ctx: None)
        previous.setattr("billing.seed.seed_records", lambda ctx: None)
        previous.setattr("outages.seed.seed_records", lambda ctx: None)
        previous.setattr("cytology.seed.create_choice", legacy_choice)
        previous.setattr(catalog_services, "snapshot", legacy_snapshot)
        seed_example()
    cases = demo_cases((DEMO_RELEASE, DEMO_RESCREEN_CHANGED))
    screener = User.objects.get(username="demo_cytotechnologist")
    pathologist = User.objects.get(username="demo_pathologist")
    issue(screener, cases[DEMO_RELEASE], password=PASSWORD)
    _issue_changed_example(pathologist, cases[DEMO_RESCREEN_CHANGED])

    with restore_release():
        # The old catalog writer's snapshots are compatible with the new database defaults.
        # Reverse the additive migrations to exercise the upgrade with that history in place.
        migrate(("catalog", "0007_gynecology_settings"))
        assert CorrelationReview._meta.db_table not in connection.introspection.table_names()
        assert demo.is_sealed(Lab.objects.get())
        grants = archive(User.user_permissions.through, User.groups.through)
        history = archive(
            AuditEvent,
            GynecologyAuthority,
            GynecologyHistory,
            GynecologyScreen,
            GynecologyRelease,
            ReportFile,
            ReportVersion,
            *RESCREEN_MODELS,
        )
        choice_audits = [
            event
            for event in history[AuditEvent]
            if event["object_type"] == "catalog.gynecologychoice"
        ]
        assert len(choice_audits) == 3
        for event in choice_audits:
            assert event["before"] == {}
            assert later_fields.isdisjoint(event["after"])

    assert not ReportTemplate.objects.exists() and not ReportTemplateRevision.objects.exists()
    command("seed_demo")
    assert not ReportTemplate.objects.exists() and not ReportTemplateRevision.objects.exists()
    assert archive(*grants) == grants
    # An older demonstration gains the billing charge rules, the export target, the list of
    # reportable tumors, the clinical tests and their case type, once. Nothing else is recorded.
    after = archive(*history)
    added = [row for row in after[AuditEvent] if row["object_type"] == "billing.chargerule"]
    assert [row["action"] for row in added] == ["chargerule.created"] * len(RULES)
    target = [row for row in after[AuditEvent] if row["object_type"] == "outbound.exporttarget"]
    assert [row["action"] for row in target] == ["export_target.created"]
    added += target
    tumors = [row for row in after[AuditEvent] if row["object_type"] == "reportable.reportablelist"]
    assert sorted(row["action"] for row in tumors) == [
        "reportable_list.created",
        "reportable_list.rules_added",
    ]
    added += tumors
    clinical = {
        "catalog.clinicalsection",
        "catalog.specimentype",
        "catalog.unit",
        "catalog.clinicaltest",
        "catalog.resultfield",
        "catalog.referenceinterval",
    }
    tests = [row for row in after[AuditEvent] if row["object_type"] in clinical]
    assert {row["object_type"] for row in tests} == clinical
    added += tests
    types = [row for row in after[AuditEvent] if row["object_type"] == "catalog.casetype"]
    types = [row for row in types if row["after"].get("kind") == "clinical"]
    assert [row["action"] for row in types] == ["casetype.created"]
    added += types
    after[AuditEvent] = [row for row in after[AuditEvent] if row not in added]
    assert after == history
    assert Case.objects.count() == 24
    assert GynecologyChoice.objects.count() == GynecologyChoiceRevision.objects.count() == 3
    assert not GynecologyChoice.objects.filter(requires_correlation=True).exists()
    assert not GynecologyChoiceRevision.objects.filter(requires_correlation=True).exists()
    assert not GynecologyChoice.objects.filter(is_unsatisfactory__isnull=False).exists()
    assert not GynecologyChoiceRevision.objects.filter(is_unsatisfactory__isnull=False).exists()
    assert not correlation_rows(pathologist, "all").exists()
    assert not CorrelationReview.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_upgrading_a_sealed_intake_demo_does_not_add_grants_or_change_routes(monkeypatch):
    executor = MigrationExecutor(connection)
    heads = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(
            [
                ("accounts", "0006_review_access_records"),
                ("catalog", "0006_marker_catalog"),
                ("cytology", "0005_gynecology_history"),
            ]
        )
        assert Entry._meta.db_table not in connection.introspection.table_names()
        with (
            before_clinical_results(),
            before_result_flags(),
            monkeypatch.context() as previous,
        ):
            previous.setattr("reports.seed._seed_remote_sites", lambda ctx, actor: None)
            previous.setattr("reports.seed._seed_section_codes", lambda ctx, actor: None)
            previous.setattr("catalog.seed._seed_report_template", lambda *args: None)
            previous.setattr("catalog.seed._seed_clinical", lambda *args: None)
            previous.setattr("billing.seed.seed_setup", lambda ctx: None)
            previous.setattr("outbound.seed.seed_setup", lambda ctx: None)
            previous.setattr("reportable.seed.seed_setup", lambda ctx: None)
            previous.setattr("billing.seed.seed_records", lambda ctx: None)
            previous.setattr("cases.seed.DEMO_SEND_OUT_CASES", {})
            # The current draft writer checks intraoperative entries even on this earlier schema.
            previous.setattr(Entry, "objects", Entry.objects.none())
            previous.setattr("core.management.commands.seed_demo.SUPERVISE_CYTOLOGY_ROLES", ())
            previous.setattr("core.management.commands.seed_demo.RESCREEN_CYTOLOGY_ROLES", ())
            previous.setattr("core.management.commands.seed_demo.AUTHORIZE_DISPOSAL_ROLES", ())
            previous.setattr("core.management.commands.seed_demo.RECORD_RESULTS_ROLES", ())
            previous.setattr("core.management.commands.seed_demo.REVIEW_RESULTS_ROLES", ())
            previous.setattr("cytology.seed.seed_setup", lambda ctx: None)
            previous.setattr("cytology.screening.hold_workload", lambda user_id: None)
            case = seed_example()
        assert demo.is_sealed(Lab.objects.get())
        history = GynecologyHistory.objects.values().get(case=case)
        screening = Screening.objects.values().get()
        grants = sorted(
            User.user_permissions.through.objects.values_list("user_id", "permission_id")
        )
    finally:
        MigrationExecutor(connection).migrate(heads)
        create_permissions(apps.get_app_config("accounts"), verbosity=0)
    assert not ReportTemplate.objects.exists() and not ReportTemplateRevision.objects.exists()
    assert seed_example().pk == case.pk
    with pytest.raises(CommandError, match="REFUSING TO PUBLISH"):
        command("seed_demo", announce_accounts=True)
    assert (
        not Announcement.objects.exists()
        and not User.objects.filter(credentials_locked=True).exists()
    )
    assert (
        sorted(User.user_permissions.through.objects.values_list("user_id", "permission_id"))
        == grants
    )
    assert Case.objects.count() == 20 and GynecologyWorkflow.objects.get().pk == case.pk
    assert GynecologyHistory.objects.values().get() == history
    assert Screening.objects.values().get() == screening
    assert not ReportTemplate.objects.exists() and not ReportTemplateRevision.objects.exists()
    assert not Entry.objects.exists()
    assert not GynecologyChoice.objects.exists() and not GynecologyAuthority.objects.exists()
    assert not GynecologyScreen.objects.exists()
    assert not any(model.objects.exists() for model in RESCREEN_MODELS)
    assert not any(model.objects.exists() for model in (WorkloadPolicy, WorkloadLimit, WorkloadDay))
