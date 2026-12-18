"""The worklist follows local signed findings and the patient's merged history."""

import pytest
from django.db.models import Count, Min

from cases.tests.test_correction_services import other_patient as other_patient
from cases.tests.test_patient_merges import duplicate as duplicate
from cytology.correlation_selectors import correlation_rows, review, trigger
from histology.tests.conftest import assistant as assistant
from histology.tests.conftest import he as he
from referrals.tests.test_dispatch import outside as outside
from reports.tests.addenda import synthetic_pdf as synthetic_pdf
from reports.tests.conftest import fresh_limits as fresh_limits
from reports.tests.conftest import lab as lab
from reports.tests.conftest import signer as signer
from reports.tests.conftest import slide_case as slide_case
from reports.tests.conftest import viewer_signer as viewer_signer
from reports.tests.test_referral_release import linked as linked
from reports.tests.test_referral_release import sent as sent

from .correlation_helpers import correlation_cases as correlation_cases

pytestmark = pytest.mark.django_db


def test_signed_peers_appear_independently_and_zero_remains_discoverable(signer, correlation_cases):
    current = correlation_cases.flagged()
    assert not correlation_rows(signer).exists()
    selected = correlation_rows(signer, "all").get()
    assert selected.current and selected.trigger_id == current.pk and selected.peer_id is None
    assert trigger(signer, current.pk).peers == ()
    prior = correlation_cases.negative()
    first = correlation_cases.surgery()
    second = correlation_cases.surgery()
    rows = correlation_rows(signer)
    assert rows.aggregate(count=Count("pk"), oldest=Min("signed_at")) == {
        "count": 3,
        "oldest": current.signed_at,
    }
    page = trigger(signer, current.pk)
    assert page.current and page.trigger.origin.pk == current.pk
    assert {(row.peer_id, row.kind) for row in page.peers} == {
        (prior.pk, "lookback"),
        (first.pk, "histology"),
        (second.pk, "histology"),
    }
    assert correlation_rows(signer, "all").count() == 1
    assert review(signer, current.pk, current.pk) is None
    assert review(signer, prior.pk, current.pk) is None
    detail = review(signer, current.pk, first.pk)
    assert detail.trigger.origin == detail.trigger.source == detail.trigger.latest
    assert detail.peer.origin.pk == first.pk
    assert detail.can_amend and len(detail.evidence) == 64
    assert detail.evidence == review(signer, current.pk, first.pk).evidence


@pytest.mark.parametrize(
    ("zone", "date", "lower"),
    [
        ("America/New_York", (2024, 2, 29), (2019, 2, 28)),
        ("America/St_Johns", (2013, 11, 2), (2008, 11, 2)),
        ("America/Sao_Paulo", (2023, 11, 4), (2018, 11, 4)),
        ("Pacific/Apia", (2016, 12, 30), (2011, 12, 30)),
    ],
)
def test_database_and_laboratory_boundaries_agree(settings, zone, date, lower):
    from datetime import date as day
    from datetime import datetime, timedelta

    from django.db import connection

    from cases.days import day_start, laboratory_zone

    settings.TIME_ZONE = zone
    at = datetime(*date, 13, 15, tzinfo=laboratory_zone())
    start = day_start(day(*lower))
    before = timedelta(microseconds=1)
    with connection.cursor() as cursor:
        for receipt, eligible in (
            (start - before, False),
            (start, True),
            (at - before, True),
            (at, False),
            (at + before, False),
        ):
            cursor.execute(
                "SELECT cytology_correlation_in_range('lookback', %s, %s, %s)",
                (at, receipt, zone),
            )
            assert cursor.fetchone()[0] is eligible


def test_receipt_corrected_before_issue_controls_delayed_negative(
    signer, correlation_cases, screener, supervisor, make_user
):
    from datetime import timedelta

    from cases.days import day_start, laboratory_date
    from cases.tests.test_correction_services import correct
    from reports.tests.gynecology_helpers import issue

    from .primary_helpers import screen
    from .rescreen_helpers import complete_review

    current = correlation_cases.flagged()
    day = laboratory_date(current.signed_at)
    lower = day_start(
        day.replace(year=day.year - 5, day=min(day.day, 28) if day.month == 2 else day.day)
    )
    outside = lower - timedelta(microseconds=1)
    dates = dict(received_at=outside, collected_on=laboratory_date(outside))
    old = correlation_cases.negative(**dates)
    case = correlation_cases.examined(**dates)
    correct(supervisor, case, details={"received_at": lower})
    screen(screener, case, correlation_cases.negative_choice, correlation_cases.adequacy)
    complete_review(make_user, case)
    correlation_cases.assign(case)
    peer = issue(signer, case)
    assert peer.signed_at > current.signed_at and old.signed_at > current.signed_at
    item = correlation_rows(signer).get()
    assert item.peer_id == peer.pk and item.peer_received_at == lower


def test_only_the_effective_historical_release_classifies_a_signed_case(
    signer, correlation_cases, screener, supervisor
):
    from reports.models import GynecologyRelease
    from reports.tests.gynecology_helpers import issue

    from .primary_helpers import revise, screen

    case = correlation_cases.examined()
    original = correlation_cases.flagged_choice
    primary = screen(screener, case, original, correlation_cases.adequacy)
    later = revise(supervisor, original, position=2)
    correlation_cases.assign(case)
    current = issue(signer, case)
    negative = correlation_cases.negative()
    assert GynecologyRelease.objects.get(case_id=case.pk).effective_interpretation == later
    assert primary.interpretation == original
    revise(supervisor, later, requires_correlation=False)
    revise(supervisor, correlation_cases.negative_choice, is_active=False)
    assert correlation_rows(signer).get().trigger_id == current.pk
    assert review(signer, current.pk, negative.pk).current


def test_histology_only_reopens_on_a_new_signed_diagnosis_or_comment(signer, correlation_cases):
    from django.core.exceptions import ValidationError

    from cytology.correlation import record_review
    from reports.tests.addenda import addendum
    from reports.tests.amendments import amendment, saved

    from .test_correlation import form

    left, right = correlation_cases.flagged(), correlation_cases.surgery()
    case = right.report.case
    initial = form(signer, (left, right))
    saved(signer, case, right, values=[("comment:A", "Proposed wording.")])
    assert correlation_rows(signer).get().peer_id == right.pk
    with pytest.raises(ValidationError, match="changed"):
        record_review(**initial)
    add = addendum(signer, case, right)
    page = review(signer, left.pk, right.pk)
    assert page.peer.latest.pk == add.pk and page.peer.source.pk == page.peer.origin.pk == right.pk
    decision = record_review(**form(signer, (left, right)))
    assert decision.peer_source == right and decision.peer_latest_id == add.pk
    other = amendment(signer, case, add, values=[("site:A", "Updated example site.")])
    assert not correlation_rows(signer).exists()
    page = review(signer, left.pk, right.pk)
    assert page.peer.source.pk == other.pk and page.head.peer_source.pk == right.pk
    amended = amendment(signer, case, other, values=[("comment:A", "New signed description.")])
    assert correlation_rows(signer).get().peer_id == amended.pk
    retired = review(signer, left.pk, right.pk)
    assert not retired.current and not retired.evidence and retired.head.pk == decision.pk
    assert [r.current for r in trigger(signer, left.pk).peers] == [True, False]


@pytest.mark.parametrize("has_draft", [False, True])
def test_send_out_review_blocks_only_its_own_shared_version(
    signer, viewer_signer, correlation_cases, linked, sent, supervisor, has_draft
):
    from django.contrib.auth.models import Permission
    from django.core.exceptions import PermissionDenied, ValidationError
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from accounts.roles import PATIENT_CAPABILITY
    from cytology.correlation import record_review
    from referrals import sources
    from referrals.tests.test_sources import SECOND, intake
    from reports.tests.amendments import saved
    from reports.tests.test_referral_release import correct, issue

    from .test_correlation import significant

    case, first, source = linked
    addition = issue(viewer_signer, case, first, source)
    amended = correct(viewer_signer, case, addition)
    flagged = correlation_cases.flagged()
    if has_draft:
        saved(signer, case, amended)
    initial = review(signer, flagged.pk, first.pk)
    assert initial.peer.source.pk == amended.pk and not initial.peer.amendment_blocked
    submission = significant(signer, (flagged, first), target_id=amended.pk)
    if has_draft:
        submission.update(
            reuse_draft=True, category_id=None, category_revision=None, amendment_reason=""
        )
    sources.upload(**intake(supervisor, sent, SECOND))

    with CaptureQueriesContext(connection) as queries:
        blocked = review(signer, flagged.pk, first.pk)
    for query in queries:
        assert not any(
            column in query["sql"]
            for column in ('"content"', '"amendment_values"', '"pdf"', '"report_number"')
        )
    assert blocked.peer.amendment_blocked and not blocked.trigger.amendment_blocked
    assert blocked.peer.draft_id == initial.peer.draft_id
    assert blocked.evidence != initial.evidence
    with pytest.raises(ValidationError, match="changed"):
        record_review(**submission)
    with pytest.raises(PermissionDenied):
        record_review(**(submission | {"evidence": blocked.evidence}))
    signer.user_permissions.add(Permission.objects.get(codename=PATIENT_CAPABILITY))
    restored = review(signer, flagged.pk, first.pk)
    assert not restored.peer.amendment_blocked and restored.head is None


def test_signed_change_away_and_back_retains_history_and_starts_fresh_work(
    signer, correlation_cases
):
    import json

    from cytology.correlation import record_review
    from reports.models import ReportVersion
    from reports.tests.addenda import addendum
    from reports.tests.amendments import amendment

    from .test_correlation import form

    left, right = correlation_cases.flagged(), correlation_cases.surgery()
    decision = record_review(**form(signer, (left, right)))
    case = left.report.case
    add = addendum(signer, case, left)
    key = "gynecology:interpretation"
    away = amendment(signer, case, add, values=[(key, str(correlation_cases.negative_choice.pk))])
    assert not correlation_rows(signer).exists()
    assert not correlation_rows(signer, "all").get().current
    assert trigger(signer, left.pk).peers[0].review_id == decision.pk
    restored = amendment(
        signer, case, away, values=[(key, str(correlation_cases.flagged_choice.pk))]
    )
    row = correlation_rows(signer).get()
    assert row.trigger_id == restored.pk and row.signed_at == restored.signed_at
    assert set(correlation_rows(signer, "all").values_list("trigger_id", flat=True)) == {
        restored.pk,
        left.pk,
    }
    issued = ReportVersion.objects.with_content().get(pk=restored.pk)
    finding = json.loads(issued.content)["gynecology"]["interpretation"]
    assert finding["corrected_in"] == row.trigger_version
    assert review(signer, restored.pk, right.pk).head is None
    assert review(signer, left.pk, right.pk).head.pk == decision.pk


def test_transitive_merges_expand_work_without_moving_completed_history(
    signer, correlation_cases, supervisor, patient, duplicate, other_patient
):
    from django.core.exceptions import PermissionDenied, ValidationError
    from django.db import connection

    from cases.tests.test_patient_merges import merge
    from cytology.correlation import record_review
    from patients.services import IDENTIFIERS_LOCK
    from patients.tests.test_patient_data_carriers_are_detected import assert_safe_carrier

    from .test_correlation import form

    current = correlation_cases.flagged()
    peer = correlation_cases.surgery(patient=duplicate)
    late = correlation_cases.negative(patient=other_patient)
    assert not correlation_rows(signer).exists()
    assert review(signer, current.pk, peer.pk) is None
    merge(supervisor, duplicate, patient)
    initial = form(signer, (current, peer))
    merge(supervisor, other_patient, duplicate)
    with pytest.raises(ValidationError, match="changed"):
        record_review(**initial)

    # Neither signed case names the survivor. Resolve the family again under the locks.
    family = (patient, duplicate, other_patient)
    reads = []

    def track(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if "pg_advisory_xact_lock_shared" in sql and params == list(IDENTIFIERS_LOCK):
            reads.append("identifier lock")
        if "patients_patient" in sql:
            assert [column.name for column in context["cursor"].description] == ["id"]
            if "FOR SHARE" in sql:
                assert params == [sorted(record.pk for record in family)]
                reads.append("patient locks")
            else:
                assert params == [patient.pk]
                reads.append("family")
        return result

    fresh = form(signer, (current, peer))
    with connection.execute_wrapper(track):
        with pytest.raises(PermissionDenied):
            review(supervisor, current.pk, peer.pk)
        with pytest.raises(PermissionDenied):
            record_review(**(fresh | {"actor": supervisor}))
        assert not reads
        entry = record_review(**fresh)
    assert reads == ["family", "identifier lock", "patient locks", "family"]
    assert entry.trigger_patient_id == patient.pk and entry.peer_patient_id == duplicate.pk
    assert correlation_rows(signer).get().peer_id == late.pk
    detail = review(signer, current.pk, peer.pk)
    assert (
        detail.head.trigger_patient_id == patient.pk and detail.head.peer_patient_id == duplicate.pk
    )
    assert detail.current and detail.head.pk == entry.pk
    assert not hasattr(detail, "family")
    markers = [
        value
        for record in family
        for value in (record.number, record.family_name, record.given_names, record.birth_date)
    ]
    assert_safe_carrier(detail, markers=markers)


def test_rescreen_decision_can_open_work_from_an_initial_negative(
    correlation_cases, screener, signer, make_user, supervisor
):
    from reports.models import GynecologyRelease
    from reports.tests.gynecology_helpers import issue

    from .primary_helpers import revise, screen
    from .rescreen_helpers import authorize, configure, decide, draw, rescreen

    configure(make_user("admin-reviews", "admin"), 100)
    case = correlation_cases.examined()
    primary = screen(screener, case, correlation_cases.negative_choice, correlation_cases.adequacy)
    independent = authorize(make_user("review-alternative", "billing"))
    draw(independent, case)
    rescreen(independent, case, correlation_cases.flagged_choice)
    decision = decide(signer, case, correlation_cases.flagged_choice)
    effective = revise(supervisor, correlation_cases.flagged_choice, position=3)
    correlation_cases.assign(case)
    released = issue(signer, case)
    link = GynecologyRelease.objects.get(case_id=case.pk)
    assert link.screen == primary and link.decision == decision
    assert link.effective_interpretation == effective
    assert correlation_rows(signer, "all").get().trigger_id == released.pk


def test_only_signed_local_surgery_qualifies_even_across_clients(
    correlation_cases,
    signer,
    accessioner,
    accession_args,
    other_clinic,
    supervisor,
    patient,
    duplicate,
):
    from django.core.exceptions import ValidationError
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from cases.tests.test_correction_services import cancel, move
    from catalog.models import CaseKind, CaseType
    from histology.tests.helpers import accession_case

    consult = CaseType.objects.create(
        code="CONS", name="Example consultation", kind=CaseKind.SURGICAL, prefix="CN"
    )
    other = correlation_cases.surgery(legacy_consultation=consult)
    unsigned = accession_case(actor=accessioner, **accession_args())
    cancelled = accession_case(actor=accessioner, **accession_args())
    cancel(supervisor, cancelled)
    prior = correlation_cases.surgery(client=other_clinic)
    current = correlation_cases.flagged()
    with CaptureQueriesContext(connection) as captured:
        row = correlation_rows(signer).get()
    assert row.peer_id == prior.pk and row.trigger_id == current.pk
    assert row.peer_case_id not in (other.report.case_id, unsigned.pk, cancelled.pk)
    for query in captured:
        assert not any(
            column in query["sql"]
            for column in ('"content"', '"amendment_values"', '"cause"', '"reason"', '"pdf"')
        )
    # There is no post-sign-out patient move. Merges are the only way to expand the family.
    with pytest.raises(ValidationError):
        move(supervisor, prior.report.case, patient, duplicate)


def test_type_edits_cannot_add_or_remove_a_signed_candidate(
    signer, supervisor, surgical, correlation_cases
):
    from django.core.exceptions import ValidationError

    from catalog.models import CaseKind, CaseType

    from .test_workflow import change_type

    consult = CaseType.objects.create(
        code="OTHER", name="Other review", kind=CaseKind.SURGICAL, prefix="OT"
    )
    current = correlation_cases.flagged()
    included = correlation_cases.surgery()
    excluded = correlation_cases.surgery(legacy_consultation=consult)
    evidence = review(signer, current.pk, included.pk).evidence
    for case_type, target in ((surgical, CaseKind.CONSULTATION), (consult, CaseKind.SURGICAL)):
        with pytest.raises(ValidationError, match="signed report"):
            change_type(supervisor, case_type, kind=target)
        change_type(supervisor, case_type, name=f"Retired {case_type.name}", is_active=False)
    assert correlation_rows(signer).get().peer_id == included.pk
    assert review(signer, current.pk, included.pk).evidence == evidence
    assert review(signer, current.pk, excluded.pk) is None
